# -*- coding: utf-8 -*-
"""低空经济板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。低空经济 74 只原来 19 个扁平标签
（零部件 13、物流 7、eVTOL 6、无人机 7、碳纤维 6、空管 5、智慧灯杆 5 …），
标签是按「新闻热点词」而非产业链打的。本次按产业链重组为 **8 二级 / 20 三级**：

  整机与飞行器（10）: eVTOL与飞行汽车 4 / 无人机制造 4 / 通航与轻型飞机 2
  动力与电驱（10）: 发动机与传动 5 / 电机与电驱 3 / 电池与电源 2
  材料与结构（13）: 碳纤维与复材 5 / 结构件与精密件 6 / 电子与电源配套 2
  空管与通信导航（11）: 空管系统与雷达 8 / 通信与导航 3
  基础设施与保障（9）: 智慧灯杆与起降点 3 / 维保与机务 4 / 地面保障与航材 2
  低空装备（3）: 装备与产线 3
  应用与运营（12）: 物流配送 6 / 文旅与消费 4 / 通航运营与作业 2
  规划设计与配套（6）: 规划设计与咨询 4 / 供应链与地面接驳 2

分类依据：主营 + 东财 F10 行业（`tmp/la_em_boards.json`）+ 逐股主营。

规则（沿用「只增不改」）：只改**低空经济槽**（category=低空经济）的 concept；
其它板块槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为低空经济）。
concept 形如 `二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_la_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_la_hierarchy_20261205.py --apply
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
BOARD = "低空经济"

L_AIR = "整机与飞行器"
L_PWR = "动力与电驱"
L_MAT = "材料与结构"
L_ATC = "空管与通信导航"
L_INF = "基础设施与保障"
L_EQ = "低空装备"
L_OPS = "应用与运营"
L_PLN = "规划设计与配套"

GROUPS = OrderedDict([
    (L_AIR, OrderedDict([
        ("eVTOL与飞行汽车", "002085,002097,300411,601238"),
        ("无人机制造", "002389,603261,688070,688297"),
        ("通航与轻型飞机", "600038,600843"),
    ])),
    (L_PWR, OrderedDict([
        ("发动机与传动", "000738,001696,600178,603308,603950"),
        ("电机与电驱", "300484,300681,600580"),
        ("电池与电源", "002660,688567"),
    ])),
    (L_MAT, OrderedDict([
        ("碳纤维与复材", "000420,002669,300690,600862,605001"),
        ("结构件与精密件", "002363,002590,002708,002984,300900,301398"),
        ("电子与电源配套", "002735,300975"),
    ])),
    (L_ATC, OrderedDict([
        ("空管系统与雷达", "000801,002253,003004,300542,600562,600990,688522,688631"),
        ("通信与导航", "300177,301248,688387"),
    ])),
    (L_INF, OrderedDict([
        ("智慧灯杆与起降点", "301002,603679,605178"),
        ("维保与机务", "002023,300424,300719,605056"),
        ("地面保障与航材", "001316,002111"),
    ])),
    (L_EQ, OrderedDict([
        ("装备与产线", "002006,002520,002957"),
    ])),
    (L_OPS, OrderedDict([
        ("物流配送", "002120,002352,002376,002682,300771,603879"),
        ("文旅与消费", "000524,002419,300859,600576"),
        ("通航运营与作业", "000099,002999"),
    ])),
    (L_PLN, OrderedDict([
        ("规划设计与咨询", "300284,300989,301091,603018"),
        ("供应链与地面接驳", "000701,000868"),
    ])),
])

DESCS = {
    L_AIR: "整机与飞行器：eVTOL、无人机与通航整机。",
    f"{L_AIR}-eVTOL与飞行汽车": "eVTOL 整机、飞行汽车与整机合作方。",
    f"{L_AIR}-无人机制造": "军用/工业无人机整机与总装。",
    f"{L_AIR}-通航与轻型飞机": "直升机、轻型运动飞机整机。",
    L_PWR: "动力与电驱：发动机、电机电驱与电池电源。",
    f"{L_PWR}-发动机与传动": "航空发动机控制系统、整机与叶片。",
    f"{L_PWR}-电机与电驱": "电机、电控与电驱总成。",
    f"{L_PWR}-电池与电源": "动力电池与机载电源。",
    L_MAT: "材料与结构：复材、结构件与电子配套。",
    f"{L_MAT}-碳纤维与复材": "碳纤维原丝、预浸料、胶粘剂与复材件。",
    f"{L_MAT}-结构件与精密件": "航空结构件、工装、轴承、制动与镁铝合金件。",
    f"{L_MAT}-电子与电源配套": "电子元器件分销与薄膜电容等配套。",
    L_ATC: "空管与通信导航：空管雷达、系统平台与通信导航。",
    f"{L_ATC}-空管系统与雷达": "空管系统、监视雷达、低空安防与气象雷达。",
    f"{L_ATC}-通信与导航": "5G 通信、北斗定位与测绘导航。",
    L_INF: "基础设施与保障：灯杆起降点、维保机务与地面保障。",
    f"{L_INF}-智慧灯杆与起降点": "智慧灯杆、照明与低空起降基础设施。",
    f"{L_INF}-维保与机务": "航空维修、模拟机、MRO 工具与培训。",
    f"{L_INF}-地面保障与航材": "空港地面设备、航材与航空油料。",
    L_EQ: "低空装备：复材产线、机床与自动化装备。",
    f"{L_EQ}-装备与产线": "碳纤维产线、航空机床与装配检测设备。",
    L_OPS: "应用与运营：物流配送、文旅消费与通航作业。",
    f"{L_OPS}-物流配送": "快递、货运、无人机配送与智能物流柜。",
    f"{L_OPS}-文旅与消费": "低空旅游、景区与消费场景。",
    f"{L_OPS}-通航运营与作业": "通航运营与农业植保等作业服务。",
    L_PLN: "规划设计与配套：规划设计咨询与供应链接驳。",
    f"{L_PLN}-规划设计与咨询": "低空经济规划、交通设计与平台咨询。",
    f"{L_PLN}-供应链与地面接驳": "供应链贸易与地面接驳车辆。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get(BOARD) or {}).keys())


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


def board_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == BOARD]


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
        slots = board_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = BOARD
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"la_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"la_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "la" / f"la_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
