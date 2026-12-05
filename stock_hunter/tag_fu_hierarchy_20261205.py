# -*- coding: utf-8 -*-
"""可控核聚变板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。可控核聚变 37 只原来 12 个扁平标签，
「其他」3 只与「聚变更新」1 只是结构噪声，超导磁体 8 只最大。本次按聚变装置
部件链重排为 **5 二级 / 11 三级**：

  磁体与超导（8）: 超导磁体与带材 8
  第一壁与材料（9）: 第一壁材料 5 / 第一壁产品 3 / 绝缘与配套 1
  真空低温与电源（9）: 真空与泵组 2 / 热管理与制冷 3 / 电源与加热 4
  阀门密封与电缆（6）: 阀门与密封 4 / 电缆与超导线 2
  工程与业主（5）: 核电业主与工程 4 / 装备与配套 1

分类依据：东财 F10 行业（`tmp/fu_em_boards.json`：小金属-钨/钼、通用设备-制冷/
金属制品、电网设备、通信线缆）+ 逐股主营；旧「其他」按实际产品落到密封件与配套。

规则（沿用「只增不改」）：只改**可控核聚变槽**（category=可控核聚变）的 concept；
其它板块槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_fu_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_fu_hierarchy_20261205.py --apply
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
BOARD = "可控核聚变"

L_MAG = "磁体与超导"
L_WALL = "第一壁与材料"
L_VAC = "真空低温与电源"
L_VLV = "阀门密封与电缆"
L_OWN = "工程与业主"

GROUPS = OrderedDict([
    (L_MAG, OrderedDict([
        ("超导磁体与带材", "600105,600363,600468,600577,603011,603308,688122,688776"),
    ])),
    (L_WALL, OrderedDict([
        ("第一壁材料", "000657,000962,600549,601958,603993"),
        ("第一壁产品", "000969,002149,002842"),
        ("绝缘与配套", "601208"),
    ])),
    (L_VAC, OrderedDict([
        ("真空与泵组", "002158,300441"),
        ("热管理与制冷", "000811,002639,300990"),
        ("电源与加热", "000400,600406,600875,601179"),
    ])),
    (L_VLV, OrderedDict([
        ("阀门与密封", "000777,002438,300470,603699"),
        ("电缆与超导线", "600487,603606"),
    ])),
    (L_OWN, OrderedDict([
        ("核电业主与工程", "002167,003816,601611,601985"),
        ("装备与配套", "002389"),
    ])),
])

DESCS = {
    L_MAG: "磁体与超导：超导磁体、带材与磁体制造。",
    f"{L_MAG}-超导磁体与带材": "高温超导带材、超导磁体与磁体绕制。",
    L_WALL: "第一壁与材料：面向等离子体材料、产品与绝缘配套。",
    f"{L_WALL}-第一壁材料": "钨、钼、钽等面向等离子体材料。",
    f"{L_WALL}-第一壁产品": "第一壁/偏滤器部件与包层产品。",
    f"{L_WALL}-绝缘与配套": "耐辐照绝缘膜与电工绝缘材料。",
    L_VAC: "真空低温与电源：真空泵组、低温制冷与电源加热。",
    f"{L_VAC}-真空与泵组": "真空室、真空泵与低温泵机组。",
    f"{L_VAC}-热管理与制冷": "氦低温制冷、换热与热管理。",
    f"{L_VAC}-电源与加热": "脉冲电源、快控电源与辅助加热系统。",
    L_VLV: "阀门密封与电缆：真空/低温阀门、密封件与超导电缆。",
    f"{L_VLV}-阀门与密封": "真空与低温阀门、机械密封。",
    f"{L_VLV}-电缆与超导线": "超导电缆、特种电缆与线缆部件。",
    L_OWN: "工程与业主：核电业主、聚变工程与装备配套。",
    f"{L_OWN}-核电业主与工程": "核电运营方与聚变工程总承包。",
    f"{L_OWN}-装备与配套": "聚变相关装备与专用配套。",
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
        rec[f"fu_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"fu_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "fu" / f"fu_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
