# -*- coding: utf-8 -*-
"""消费电子板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。消费电子 99 只原来 17 个扁平标签：「消费电子」37（多为零部件及组装）、光学显示 25、
LED 13、被动元件 5，其余零散。本次重组为 **5 个二级 / 13 个三级**：

  消费电子终端（11）: 品牌与AI硬件 6 / 智能终端与模组 5
  消费电子制造（35）: 组装与EMS 8 / 精密结构件 10 / 连接器与线材 6 / 声学与功能件 11
  光学与显示（24）: 显示面板与模组 14 / 光学元件与镜头 10
  LED与照明（20）: LED芯片与封装 5 / 照明应用 10 / LED显示与背光 5
  被动元件与精密件（9）: 被动元件 6 / 其他电子元件 3

分类依据：主营 + 东财 F10 行业（`tmp/ce_em_boards.json`：消费电子-零部件及组装、
光学光电子-面板/光学元件/LED、元件-被动元件、照明设备等）。

规则（沿用「只增不改」）：只改**消费电子槽**（category=消费电子）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为消费电子）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_ce_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_ce_hierarchy_20261205.py --apply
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

L_TERM = "消费电子终端"
L_MFG = "消费电子制造"
L_OPT = "光学与显示"
L_LED = "LED与照明"
L_CMP = "被动元件与精密件"

GROUPS = OrderedDict([
    (L_TERM, OrderedDict([
        ("品牌与AI硬件", "002045,300790,301606,920190,301189,002861"),
        ("智能终端与模组", "001308,300857,920876,920976,301578"),
    ])),
    (L_MFG, OrderedDict([
        ("组装与EMS", "000021,601231,002925,603380,603890,600203,301383,002426"),
        ("精密结构件", "300115,002635,002855,002947,300686,301387,301567,301626,"
                  "603327,301716"),
        ("连接器与线材", "300679,301285,300843,301067,920857,002866"),
        ("声学与功能件", "002655,300868,300951,301086,300976,688079,603052,300956,"
                    "920212,920267,920701"),
    ])),
    (L_OPT, OrderedDict([
        ("显示面板与模组", "000020,000045,000509,000536,002387,002845,002876,300939,"
                      "301045,301379,605218,688781,300120,300088"),
        ("光学元件与镜头", "002036,002273,300489,300566,301421,301183,605118,920438,"
                      "001373,605588"),
    ])),
    (L_LED, OrderedDict([
        ("LED芯片与封装", "300323,002449,300219,002983,603685"),
        ("照明应用", "001326,002638,002723,002724,600261,603303,301362,300632,"
                  "300808,300317"),
        ("LED显示与背光", "300269,002654,002137,603703,300752"),
    ])),
    (L_CMP, OrderedDict([
        ("被动元件", "000636,002138,300408,603115,603989,002012"),
        ("其他电子元件", "002859,301359,301314"),
    ])),
])

DESCS = {
    L_TERM: "消费电子终端：品牌整机、AI 眼镜与智能终端。",
    f"{L_TERM}-品牌与AI硬件": "消费电子品牌、AI 眼镜与智能音频。",
    f"{L_TERM}-智能终端与模组": "显示终端、AIoT 与智能家居终端。",
    L_MFG: "消费电子制造：组装、结构件、连接与声学功能件。",
    f"{L_MFG}-组装与EMS": "ODM/EMS 整机代工与整机组装。",
    f"{L_MFG}-精密结构件": "精密结构件、散热与外观件。",
    f"{L_MFG}-连接器与线材": "连接器、精密线材与转接。",
    f"{L_MFG}-声学与功能件": "声学器件、功能性精密件与模切。",
    L_OPT: "光学与显示：面板模组、偏光片、光学镜头与膜材。",
    f"{L_OPT}-显示面板与模组": "LCD/OLED 面板、偏光片与显示模组。",
    f"{L_OPT}-光学元件与镜头": "光学镜头、棱镜、光学膜与红外光学。",
    L_LED: "LED与照明：芯片封装、照明应用与 LED 显示。",
    f"{L_LED}-LED芯片与封装": "LED 芯片、封装与背光。",
    f"{L_LED}-照明应用": "通用/商业照明与健康照明。",
    f"{L_LED}-LED显示与背光": "LED 显示屏、背光模组与灯条。",
    L_CMP: "被动元件与精密件：电容、电感、载带与微动开关。",
    f"{L_CMP}-被动元件": "MLCC、电感、电子陶瓷与铝电解电容。",
    f"{L_CMP}-其他电子元件": "载带、微动开关与网络变压器。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("消费电子") or {}).keys())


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


def ce_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "消费电子"]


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
        slots = ce_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "消费电子"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"ce_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "消费电子", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"ce_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "ce" / f"ce_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
