# -*- coding: utf-8 -*-
"""光伏板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。光伏 81 只原来是 7 个扁平标签：
辅材与结构 32（占 40%）、设备 19、电池与组件 19、电站与应用 6、硅料硅片 3、
金刚石线 1、光伏导电银浆 1。本次重组为 **5 个二级 / 15 个三级**：

  硅料与硅片（4）: 硅料 1 / 硅片 3
  电池与组件（17）: 电池片与组件 14 / 光电材料与器件 3
  辅材与结构（36）: 光伏玻璃 8 / 胶膜与背板 4 / 焊带与银浆 4 / 金刚线与耗材 2 /
                   边框与支架 5 / 其他辅材 13
  设备（18）: 电池片设备 6 / 硅片与切片设备 4 / 组件与通用设备 8
  电站与应用（6）: 电站运营 4 / BIPV与工程 2

分类依据：主营 + 东财 F10 行业（`tmp/pv_em_boards.json`：光伏设备-光伏辅材/
光伏加工设备/光伏电池组件/硅料硅片/光伏主材，以及玻璃玻纤、工业金属-铝等）。

规则（沿用「只增不改」）：只改**光伏槽**（category=光伏）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为光伏）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_pv_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_pv_hierarchy_20261205.py --apply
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

L_WAFER = "硅料与硅片"
L_CELL = "电池与组件"
L_AUX = "辅材与结构"
L_EQ = "设备"
L_PLANT = "电站与应用"

GROUPS = OrderedDict([
    (L_WAFER, OrderedDict([
        ("硅料", "600438"),
        ("硅片", "002129,603185,600481"),
    ])),
    (L_CELL, OrderedDict([
        ("电池片与组件", "002459,002506,002865,300051,300093,300118,300393,601012,"
                       "688223,603778,002329,688429,002218,002529"),
        ("光电材料与器件", "002428,300102,600703"),
    ])),
    (L_AUX, OrderedDict([
        ("光伏玻璃", "002623,600207,600293,600586,600819,600876,600552,603773"),
        ("胶膜与背板", "603806,688680,603051,603212"),
        ("焊带与银浆", "002079,300842,688503,605376"),
        ("金刚线与耗材", "300861,300700"),
        ("边框与支架", "002578,003038,603381,603628,920007"),
        ("其他辅材", "001203,300433,300680,300699,301528,301636,301697,600118,"
                  "600879,688323,688523,300346,601615"),
    ])),
    (L_EQ, OrderedDict([
        ("电池片设备", "300751,300724,300776,688147,688726,688378"),
        ("硅片与切片设备", "300316,688556,920368,002943"),
        ("组件与通用设备", "688516,603396,300757,002008,688170,300450,301325,688596"),
    ])),
    (L_PLANT, OrderedDict([
        ("电站运营", "301046,603366,920770,688517"),
        ("BIPV与工程", "002135,603098"),
    ])),
])

DESCS = {
    L_WAFER: "硅料与硅片：多晶硅料与单晶硅片。",
    f"{L_WAFER}-硅料": "多晶硅/颗粒硅料。",
    f"{L_WAFER}-硅片": "单晶硅棒/硅片与大尺寸薄片化。",
    L_CELL: "电池与组件：电池片、组件与光电材料。",
    f"{L_CELL}-电池片与组件": "PERC/TOPCon/HJT 电池片与组件一体化。",
    f"{L_CELL}-光电材料与器件": "锗衬底、LED 外延等光伏相关光电材料。",
    L_AUX: "辅材与结构：玻璃、胶膜、焊带银浆、边框支架等。",
    f"{L_AUX}-光伏玻璃": "光伏压延玻璃、面板玻璃与光伏一体化玻璃。",
    f"{L_AUX}-胶膜与背板": "EVA/POE 胶膜、背板与封装胶黏材料。",
    f"{L_AUX}-焊带与银浆": "光伏焊带、导电银浆与银粉。",
    f"{L_AUX}-金刚线与耗材": "金刚线、切片耗材与磨具。",
    f"{L_AUX}-边框与支架": "铝边框、支架与跟踪系统。",
    f"{L_AUX}-其他辅材": "接线盒、碳碳复材、膜材料等光伏配套。",
    L_EQ: "设备：电池片、硅片与组件制造设备。",
    f"{L_EQ}-电池片设备": "镀膜、扩散、激光与整线设备。",
    f"{L_EQ}-硅片与切片设备": "单晶炉、切片机与磨床。",
    f"{L_EQ}-组件与通用设备": "串焊、层压、检测与自动化设备。",
    L_PLANT: "电站与应用：电站运营与 BIPV 工程。",
    f"{L_PLANT}-电站运营": "光伏电站投资、运营与运维。",
    f"{L_PLANT}-BIPV与工程": "建筑光伏一体化与光伏工程。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("光伏") or {}).keys())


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


def pv_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "光伏"]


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
        slots = pv_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "光伏"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"pv_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "光伏", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"pv_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "pv" / f"pv_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
