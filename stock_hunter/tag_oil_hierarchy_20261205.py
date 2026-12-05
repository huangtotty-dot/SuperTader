# -*- coding: utf-8 -*-
"""石油板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。石油 40 只原来 9 个扁平标签
（成品油销售 5、油气设备 7、钻采设备 6、油田工程 5、钻井服务 4 …），
按油服产业链重排为 **4 二级 / 10 三级**：

  油气开采（6）: 原油开采 4 / 勘探与技术 2
  油服工程（12）: 钻井服务 4 / 油田工程 5 / 技术服务与设备 3
  油气装备（14）: 钻采设备 6 / 油气设备 6 / 管材与锻件 2
  炼化与贸易（8）: 成品油销售 5 / 炼油化工 3

分类依据：东财 F10 行业（`tmp/oil_em_boards.json`：油气开采、油服工程-油田服务/
油气及炼化工程、炼化及贸易-炼油化工/油品贸易）+ 逐股主营。

规则（沿用「只增不改」）：只改**石油槽**（category=石油）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为石油）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_oil_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_oil_hierarchy_20261205.py --apply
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
BOARD = "石油"

L_UP = "油气开采"
L_SVC = "油服工程"
L_EQ = "油气装备"
L_REF = "炼化与贸易"

GROUPS = OrderedDict([
    (L_UP, OrderedDict([
        ("原油开采", "600777,600938,601857,603619"),
        ("勘探与技术", "300157,300191"),
    ])),
    (L_SVC, OrderedDict([
        ("钻井服务", "002828,300164,600871,601808"),
        ("油田工程", "002554,600339,600583,603727,605167"),
        ("技术服务与设备", "002629,600968,920088"),
    ])),
    (L_EQ, OrderedDict([
        ("钻采设备", "000852,002278,002490,301158,603036,920943"),
        ("油气设备", "002353,300084,300370,301063,601798,603325"),
        ("管材与锻件", "002478,688377"),
    ])),
    (L_REF, OrderedDict([
        ("成品油销售", "000096,000159,000554,600028,603353"),
        ("炼油化工", "000819,600688,603637"),
    ])),
])

DESCS = {
    L_UP: "油气开采：原油开采与勘探。",
    f"{L_UP}-原油开采": "油气田开采与一体化上游。",
    f"{L_UP}-勘探与技术": "油气勘探、地震数据处理与评价技术。",
    L_SVC: "油服工程：钻井、油田工程与技术服务。",
    f"{L_SVC}-钻井服务": "钻井、压裂与油田作业服务。",
    f"{L_SVC}-油田工程": "油气田地面工程、模块化建造与 EPC。",
    f"{L_SVC}-技术服务与设备": "油田技术服务、增产与井下工具。",
    L_EQ: "油气装备：钻采设备、油气专用设备与管材锻件。",
    f"{L_EQ}-钻采设备": "钻机、采油树、抽油机与井下工具。",
    f"{L_EQ}-油气设备": "压裂、测井、仪器仪表与油气专用设备。",
    f"{L_EQ}-管材与锻件": "油井管、特钢管材与油气锻件。",
    L_REF: "炼化与贸易：炼油化工与成品油销售。",
    f"{L_REF}-成品油销售": "加油站零售与油品贸易。",
    f"{L_REF}-炼油化工": "炼油、乙烯与石化产品。",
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
        rec[f"oil_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"oil_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "oil" / f"oil_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
