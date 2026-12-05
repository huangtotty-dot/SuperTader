# -*- coding: utf-8 -*-
"""商业航天板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。商业航天 100 只原来 5 个扁平标签：
卫星通信与运营 27、卫星制造与载荷 24、航天材料与配套 24、火箭与发射 18、地面与数据应用 7。
本次重组为 **5 个二级 / 13 个三级**：

  卫星通信与运营（28）: 卫星运营与导航 7 / 卫星通信设备与终端 21
  卫星制造与载荷（24）: 卫星总体与平台 5 / 星载电子与载荷 13 / 星载结构与配套 6
  航天材料与配套（23）: 高温合金与轻量化 8 / 检测与试验 5 / 其他材料与配套 10
  火箭与发射（18）: 火箭总体与发动机 6 / 火箭结构与锻件 9 / 发射配套 3
  地面与数据应用（7）: 遥感与测控 5 / 地面站与工程 2

分类依据：主营 + 东财 F10 行业（`tmp/space_em_boards.json`：航天装备Ⅱ、军工电子Ⅱ、
通信设备、半导体等）。

规则（沿用「只增不改」）：只改**商业航天槽**（category=商业航天）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为商业航天）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_space_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_space_hierarchy_20261205.py --apply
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

L_COM = "卫星通信与运营"
L_SAT = "卫星制造与载荷"
L_MAT = "航天材料与配套"
L_ROCKET = "火箭与发射"
L_GND = "地面与数据应用"

GROUPS = OrderedDict([
    (L_COM, OrderedDict([
        ("卫星运营与导航", "601698,002151,002829,300045,688311,300762,688175"),
        ("卫星通信设备与终端", "002115,002446,002465,002512,002519,002583,002792,"
                        "300136,300322,300433,301718,600345,600775,600776,603211,"
                        "603305,603703,688153,688387,688418,688651"),
    ])),
    (L_SAT, OrderedDict([
        ("卫星总体与平台", "600118,688523,688818,603131,300455"),
        ("星载电子与载荷", "001270,002413,002935,300053,600877,600879,688270,"
                       "688375,688776,002025,301517,603267,688539"),
        ("星载结构与配套", "002600,300342,300680,300102,688668,920640"),
    ])),
    (L_MAT, OrderedDict([
        ("高温合金与轻量化", "002149,300034,002171,002297,301522,920576,002046,600592"),
        ("检测与试验", "300416,300445,301306,688682,603017"),
        ("其他材料与配套", "001316,002565,002865,300489,300699,300747,300964,600895,"
                     "603601,603679"),
    ])),
    (L_ROCKET, OrderedDict([
        ("火箭总体与发动机", "003009,600343,600501,000901,002651,300065"),
        ("火箭结构与锻件", "605123,688239,688333,688102,301005,301232,603809,001379,"
                      "920169"),
        ("发射配套", "300228,002471,605090"),
    ])),
    (L_GND, OrderedDict([
        ("遥感与测控", "688066,688568,920116,920564,000547"),
        ("地面站与工程", "301117,605598"),
    ])),
])

DESCS = {
    L_COM: "卫星通信与运营：卫星运营、导航与通信设备。",
    f"{L_COM}-卫星运营与导航": "卫星运营、北斗导航与卫星互联网终端。",
    f"{L_COM}-卫星通信设备与终端": "卫星通信设备、天线、射频与终端。",
    L_SAT: "卫星制造与载荷：卫星总体、星载电子与结构配套。",
    f"{L_SAT}-卫星总体与平台": "卫星总体设计、平台与总装。",
    f"{L_SAT}-星载电子与载荷": "星载载荷、T/R 组件、连接器与特种芯片。",
    f"{L_SAT}-星载结构与配套": "星载结构件、线缆与精密组件。",
    L_MAT: "航天材料与配套：高温合金、轻量化与检测试验。",
    f"{L_MAT}-高温合金与轻量化": "高温合金、钛材、铜材与轻量化结构。",
    f"{L_MAT}-检测与试验": "环境试验、检测服务与仪器。",
    f"{L_MAT}-其他材料与配套": "复材、激光、PCB 等航天配套材料。",
    L_ROCKET: "火箭与发射：火箭总体、发动机、结构与发射配套。",
    f"{L_ROCKET}-火箭总体与发动机": "火箭总体、固体/液体发动机与发射装备。",
    f"{L_ROCKET}-火箭结构与锻件": "火箭锻件、3D 打印、紧固件与结构件。",
    f"{L_ROCKET}-发射配套": "发射场配套、特种气体与低温装备。",
    L_GND: "地面与数据应用：遥感、测控与地面站工程。",
    f"{L_GND}-遥感与测控": "卫星遥感、测控与空天数据服务。",
    f"{L_GND}-地面站与工程": "地面站建设、安防与工程集成。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("商业航天") or {}).keys())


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


def space_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "商业航天"]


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
        slots = space_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "商业航天"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"space_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "商业航天", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"space_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "space" / f"space_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
