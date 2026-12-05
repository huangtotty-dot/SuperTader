# -*- coding: utf-8 -*-
"""地产板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。地产 66 只原来 12 个扁平标签，
「房地产开发」一条就占 40 只；「地产基建」里混着施工/水泥/园林/洁净室。
本次按产业链重组为 **6 二级 / 13 三级**：

  住宅开发（28）: 央国企与城投 15 / 民营与混合 13
  商业地产与物业（10）: 商业地产 4 / 物业与经纪 6
  基建施工（5）: 基建施工 5
  专业工程（5）: 洁净室与专业工程 5
  工程设计与园林（5）: 设计咨询 3 / 园林与市政 2
  建材与装饰（13）: 装修建材 5 / 装饰工程 3 / 水泥与基础建材 3 / 设备与配套 2

分类依据：主营 + 东财 F10 行业（`tmp/re_em_boards.json`：房地产开发-住宅/商业、
房地产服务-物业/经纪、基础建设、专业工程、水泥、装修建材、工程咨询）。

规则（沿用「只增不改」）：只改**地产槽**（category=地产）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为地产）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_re_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_re_hierarchy_20261205.py --apply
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
BOARD = "地产"

L_RES = "住宅开发"
L_CMR = "商业地产与物业"
L_CIV = "基建施工"
L_SPEC = "专业工程"
L_DSN = "工程设计与园林"
L_MAT = "建材与装饰"

GROUPS = OrderedDict([
    (L_RES, OrderedDict([
        ("央国企与城投", "000006,000011,000014,000029,000897,000965,002208,600266,"
                    "600325,600376,600510,600649,600657,600665,600683"),
        ("民营与混合", "000036,000517,000573,000620,000668,002133,002146,002244,"
                   "600094,600162,600173,600246,600503"),
    ])),
    (L_CMR, OrderedDict([
        ("商业地产", "000402,000608,600663,601155"),
        ("物业与经纪", "000007,002188,002285,600605,600743,603506"),
    ])),
    (L_CIV, OrderedDict([
        ("基建施工", "002062,002307,002628,300517,601789"),
    ])),
    (L_SPEC, OrderedDict([
        ("洁净室与专业工程", "000032,600667,601133,603163,603929"),
    ])),
    (L_DSN, OrderedDict([
        ("设计咨询", "003013,300844,600629"),
        ("园林与市政", "603316,605303"),
    ])),
    (L_MAT, OrderedDict([
        ("装修建材", "001212,002652,002785,603038,605318"),
        ("装饰工程", "002713,002963,300986"),
        ("水泥与基础建材", "002205,600801,600802"),
        ("设备与配套", "001225,002795"),
    ])),
])

DESCS = {
    L_RES: "住宅开发：央国企/城投与民营开发商。",
    f"{L_RES}-央国企与城投": "央国企、城投平台与地方国资住宅开发商。",
    f"{L_RES}-民营与混合": "民营与混合所有制住宅开发商。",
    L_CMR: "商业地产与物业：商业地产开发、物业与经纪。",
    f"{L_CMR}-商业地产": "商业综合体、写字楼与持有型地产。",
    f"{L_CMR}-物业与经纪": "物业管理、房产经纪与商业运营。",
    L_CIV: "基建施工：市政、路桥与房屋施工。",
    f"{L_CIV}-基建施工": "市政路桥、轨道交通与房屋施工总承包。",
    L_SPEC: "专业工程：洁净室与工业专业工程。",
    f"{L_SPEC}-洁净室与专业工程": "半导体/电子厂房洁净室与机电专业工程。",
    L_DSN: "工程设计与园林：设计咨询与园林市政。",
    f"{L_DSN}-设计咨询": "建筑设计、轨交与景观设计咨询。",
    f"{L_DSN}-园林与市政": "园林绿化与市政生态工程。",
    L_MAT: "建材与装饰：装修建材、装饰工程、水泥与配套设备。",
    f"{L_MAT}-装修建材": "石材、板材、涂料与家居部品。",
    f"{L_MAT}-装饰工程": "装修装饰、幕墙照明与铝模板。",
    f"{L_MAT}-水泥与基础建材": "水泥制造与水泥制品。",
    f"{L_MAT}-设备与配套": "建材产线输送设备与阀门管件。",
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
        rec[f"re_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"re_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "re" / f"re_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
