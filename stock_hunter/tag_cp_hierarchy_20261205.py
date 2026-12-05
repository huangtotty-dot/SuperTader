# -*- coding: utf-8 -*-
"""算力租赁板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。算力租赁 32 只原来**只有一个标签**
（全部「算力租赁」），猎手卡片里无法排序聚合。本次按业务实质重组为
**4 二级 / 9 三级**：

  算力运营（14）: 智算中心运营 10 / IDC与机房 3 / 超算与云服务 1
  算力设备与工程（4）: 算力设备与分销 2 / 通信工程与算力 2
  广电与边缘算力（4）: 广电算力网络 3 / 边缘算力与云游戏 1
  跨界转型算力（10）: 制造与材料跨界 4 / 服务与消费跨界 6

分类依据：东财 F10 行业（`tmp/cp_em_boards.json`）+ 逐股主营与算力业务形态；
「跨界转型算力」是如实标注——这些公司的算力业务是新增业务而非主业。

规则（沿用「只增不改」）：只改**算力租赁槽**（category=算力租赁）的 concept；
其它板块槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_cp_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_cp_hierarchy_20261205.py --apply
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
BOARD = "算力租赁"

L_OPS = "算力运营"
L_EQ = "算力设备与工程"
L_MED = "广电与边缘算力"
L_X = "跨界转型算力"

GROUPS = OrderedDict([
    (L_OPS, OrderedDict([
        ("智算中心运营", "000158,002229,002771,300166,300846,301248,301396,600410,"
                    "603636,688316"),
        ("IDC与机房", "000815,002197,603887"),
        ("超算与云服务", "920493"),
    ])),
    (L_EQ, OrderedDict([
        ("算力设备与分销", "300657,301085"),
        ("通信工程与算力", "002929,603220"),
    ])),
    (L_MED, OrderedDict([
        ("广电算力网络", "000665,600959,600996"),
        ("边缘算力与云游戏", "300113"),
    ])),
    (L_X, OrderedDict([
        ("制造与材料跨界", "002042,300798,603629,603985"),
        ("服务与消费跨界", "000818,300609,301042,301091,600186,603300"),
    ])),
])

DESCS = {
    L_OPS: "算力运营：智算中心、IDC 与超算云运营。",
    f"{L_OPS}-智算中心运营": "自建/运营智算中心并提供 GPU 算力租赁。",
    f"{L_OPS}-IDC与机房": "数据中心机柜、机房与批发型 IDC。",
    f"{L_OPS}-超算与云服务": "超算云服务与超算资源运营。",
    L_EQ: "算力设备与工程：服务器制造分销与通信机房工程。",
    f"{L_EQ}-算力设备与分销": "算力服务器、GPU 设备制造与分销。",
    f"{L_EQ}-通信工程与算力": "通信网络工程商承接算力中心建设与运营。",
    L_MED: "广电与边缘算力：广电系算力网络与边缘节点。",
    f"{L_MED}-广电算力网络": "广电网络公司参与东数西算与算力节点。",
    f"{L_MED}-边缘算力与云游戏": "网吧云、边缘算力与云游戏渲染。",
    L_X: "跨界转型算力：算力业务为新增曲线，主业非算力。",
    f"{L_X}-制造与材料跨界": "纺织、染料、结构件与锻件公司跨界算力。",
    f"{L_X}-服务与消费跨界": "化工、食品、租赁与设计服务公司跨界算力。",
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
        rec[f"cp_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"cp_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "cp" / f"cp_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
