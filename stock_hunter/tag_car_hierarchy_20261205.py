# -*- coding: utf-8 -*-
"""汽车板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。汽车 86 只原来 11 个扁平标签：零部件 25、轮毂 3、轮胎 2、铸造件 2、汽车零部件 2、
整车 1、汽车电子与安全 1、摩托车 1 …（东财行业三级几乎全为「汽车零部件」，无法直接借用）。
本次重组为 **7 个二级 / 15 个三级**：

  整车与摩托（8）: 乘用车 3 / 商用车 3 / 摩托与设计 2
  底盘与传动（13）: 转向与制动 6 / 传动与离合 6 / 底盘结构 1
  发动机与热管理（16）: 发动机零部件 10 / 热管理与管路 6
  车身与内外饰（20）: 内外饰件 12 / 车身与冲压件 8
  汽车电子与安全（14）: 电子电气与座舱 8 / 安全与三电 6
  车轮轮胎与压铸（12）: 轮胎与钢圈 6 / 轮毂与压铸 6
  制造装备（3）: 装备与模具 3

分类依据：主营 + 东财 F10 行业（`tmp/car_em_boards.json`：乘用车/商用车/摩托车、
汽车零部件-底盘与发动机系统/车身附件/汽车电子/轮胎轮毂、专业工程等）+ 逐股主营。

规则（沿用「只增不改」）：只改**汽车槽**（category=汽车）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为汽车）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_car_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_car_hierarchy_20261205.py --apply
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

L_VEH = "整车与摩托"
L_CHS = "底盘与传动"
L_ENG = "发动机与热管理"
L_BODY = "车身与内外饰"
L_ELEC = "汽车电子与安全"
L_WHEEL = "车轮轮胎与压铸"
L_EQ = "制造装备"

GROUPS = OrderedDict([
    (L_VEH, OrderedDict([
        ("乘用车", "000572,000980,600733"),
        ("商用车", "600418,600609,600686"),
        ("摩托与设计", "920058,300825"),
    ])),
    (L_CHS, OrderedDict([
        ("转向与制动", "002284,002703,603009,603586,300473,300652"),
        ("传动与离合", "002406,002434,600148,603788,605088,920146"),
        ("底盘结构", "000981"),
    ])),
    (L_ENG, OrderedDict([
        ("发动机零部件", "002448,002715,603121,603161,603178,603319,603758,301020,"
                    "301225,300816"),
        ("热管理与管路", "002454,301667,603158,603949,605255,603013"),
    ])),
    (L_BODY, OrderedDict([
        ("内外饰件", "000700,001260,001278,001319,301133,600081,603239,603725,"
                  "603730,603997,920663,920690"),
        ("车身与冲压件", "002328,300237,603352,603358,603418,605018,605128,605228"),
    ])),
    (L_ELEC, OrderedDict([
        ("电子电气与座舱", "001365,002806,002813,002870,300643,301310,301499,603786"),
        ("安全与三电", "002664,300893,301607,600699,603286,603306"),
    ])),
    (L_WHEEL, OrderedDict([
        ("轮胎与钢圈", "000599,001233,002355,002488,002593,603278"),
        ("轮毂与压铸", "002863,300695,603112,603335,603348,920202"),
    ])),
    (L_EQ, OrderedDict([
        ("装备与模具", "002510,603917,603960"),
    ])),
])

DESCS = {
    L_VEH: "整车与摩托：乘用车、商用车、摩托与设计服务。",
    f"{L_VEH}-乘用车": "乘用车整车与新能源车。",
    f"{L_VEH}-商用车": "货车、客车与商用改装。",
    f"{L_VEH}-摩托与设计": "摩托车与整车设计服务。",
    L_CHS: "底盘与传动：转向制动、传动离合与底盘结构。",
    f"{L_CHS}-转向与制动": "转向、制动、刹车片与轴承。",
    f"{L_CHS}-传动与离合": "变速器、传动轴、离合与操纵。",
    f"{L_CHS}-底盘结构": "底盘系统总成与结构件。",
    L_ENG: "发动机与热管理：发动机零部件、热管理与管路。",
    f"{L_ENG}-发动机零部件": "缸体缸套、增压器、气门、油泵与后处理。",
    f"{L_ENG}-热管理与管路": "空调、换热器、油箱与流体管路。",
    L_BODY: "车身与内外饰：内饰、外饰与冲压结构件。",
    f"{L_BODY}-内外饰件": "内外饰、座椅与密封条。",
    f"{L_BODY}-车身与冲压件": "冲压、铝型材与车身结构。",
    L_ELEC: "汽车电子与安全：电子电气、座舱、安全与三电。",
    f"{L_ELEC}-电子电气与座舱": "车机、控制器、线缆与智能座舱。",
    f"{L_ELEC}-安全与三电": "安全气囊、安全带、电驱与充电机。",
    L_WHEEL: "车轮轮胎与压铸：轮胎钢圈、铝轮毂与压铸件。",
    f"{L_WHEEL}-轮胎与钢圈": "轮胎、胎圈钢丝与钢制车轮。",
    f"{L_WHEEL}-轮毂与压铸": "铝轮毂与汽车压铸件。",
    L_EQ: "制造装备：模具与汽车装备。",
    f"{L_EQ}-装备与模具": "汽车模具、焊装与自动化装备。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("汽车") or {}).keys())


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


def car_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "汽车"]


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
        slots = car_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "汽车"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"car_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "汽车", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"car_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "car" / f"car_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
