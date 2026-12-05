# -*- coding: utf-8 -*-
"""大农业板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。大农业 129 只原来是 20 多个扁平标签
（尿素/猪/鸡鸭/种业-水稻/种业-玉米/农药/农机/供销社/林业/渔业/果蔬/棉花/菌类/牛 …），
同一个标签里混着养殖与饲料、种植与加工（如「猪」同时挂牧原与海大）。
本次重组为 **6 个二级 / 20 个三级**：

  种业（10）: 杂交水稻与麦类 4 / 玉米与经济作物 6
  种植与加工（29）: 粮食与粮油 7 / 果蔬菌类 8 / 糖与油脂 3 / 林业与橡胶 9 / 棉花 2
  养殖（36）: 生猪 11 / 家禽 9 / 肉制品与乳品 8 / 水产 8
  饲料与动保（10）: 畜禽饲料 8 / 水产饲料 2
  农资与农药（29）: 氮肥 9 / 磷复肥 4 / 农药 13 / 农资流通 3
  农机与农服（15）: 农机装备 8 / 农业机器人与数字化 3 / 综合服务 4

分类依据：主营 + 东财 F10 行业（`tmp/agri_em_boards.json`：种植业-种子/粮食种植、
养殖业-生猪/肉鸡、饲料-畜禽/水产饲料、农化制品-氮肥/磷肥/农药/复合肥、林业、渔业、
农产品加工）。旧标签「猪」「种业-玉米」等只表示板块归属，不细分养殖与饲料。

规则（沿用「只增不改」）：只改**大农业槽**（category=大农业）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为大农业）。concept 形如
`二级|二级-三级`（与 PCB/化工/医药/电力/电池 同款），并补 concept_desc。

用法：
    python stock_hunter/tag_agri_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_agri_hierarchy_20261205.py --apply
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

L_SEED = "种业"
L_PLANT = "种植与加工"
L_FARM = "养殖"
L_FEED = "饲料与动保"
L_AGRI = "农资与农药"
L_MACH = "农机与农服"

GROUPS = OrderedDict([
    (L_SEED, OrderedDict([
        ("杂交水稻与麦类", "000998,300087,300189,600313"),
        ("玉米与经济作物", "000713,002041,600354,600371,920087,920403"),
    ])),
    (L_PLANT, OrderedDict([
        ("粮食与粮油", "000019,000505,000930,600127,600598,601952,600108"),
        ("果蔬菌类", "000972,300175,600251,002772,300511,300970,300972,603336"),
        ("糖与油脂", "000626,002637,600737"),
        ("林业与橡胶", "000592,000663,002679,600076,600963,601996,600189,601118,603359"),
        ("棉花", "600359,600540"),
    ])),
    (L_FARM, OrderedDict([
        ("生猪", "000048,000735,002124,002157,001201,002714,300498,600975,"
               "603477,605296,603717"),
        ("家禽", "002234,002299,002321,002458,002746,002982,300967,300761,920371"),
        ("肉制品与乳品", "002330,600073,002840,002910,300106,300313,600965,920786"),
        ("水产", "000798,002069,002086,300094,600257,600467,600097,300268"),
    ])),
    (L_FEED, OrderedDict([
        ("畜禽饲料", "000702,000876,002385,002548,002567,603363,603609,002100"),
        ("水产饲料", "002311,002696"),
    ])),
    (L_AGRI, OrderedDict([
        ("氮肥", "000422,000683,000731,000912,002274,600123,600426,600691,601898"),
        ("磷复肥", "002999,300387,600096,603395"),
        ("农药", "000525,000553,001231,002215,002749,002942,300804,301035,"
               "603086,603639,605033,003042,920866"),
        ("农资流通", "002556,002758,603970"),
    ])),
    (L_MACH, OrderedDict([
        ("农机装备", "000816,300022,301533,601038,603029,603767,603789,920895"),
        ("农业机器人与数字化", "000157,301556,001266"),
        ("综合服务", "920964,000564,600318,600217"),
    ])),
])

DESCS = {
    L_SEED: "种业：杂交水稻、玉米与经济作物种子。",
    f"{L_SEED}-杂交水稻与麦类": "杂交水稻、小麦等粮食作物种子。",
    f"{L_SEED}-玉米与经济作物": "玉米、蔬菜等经济作物种子与种苗。",
    L_PLANT: "种植与加工：粮食、果蔬、糖油、林业与棉花。",
    f"{L_PLANT}-粮食与粮油": "粮食种植、收储与粮油加工。",
    f"{L_PLANT}-果蔬菌类": "果蔬种植加工与食用菌工厂化。",
    f"{L_PLANT}-糖与油脂": "食糖、棕榈油与油脂化工。",
    f"{L_PLANT}-林业与橡胶": "林业、人造板、园林与天然橡胶。",
    f"{L_PLANT}-棉花": "棉花种植、加工与棉业。",
    L_FARM: "养殖：生猪、家禽、水产与肉制品/乳品。",
    f"{L_FARM}-生猪": "生猪养殖与屠宰一体化。",
    f"{L_FARM}-家禽": "白羽/黄羽鸡鸭、蛋鸡与禽苗。",
    f"{L_FARM}-肉制品与乳品": "肉制品加工、乳制品与牛养殖。",
    f"{L_FARM}-水产": "水产养殖、远洋捕捞与水产加工。",
    L_FEED: "饲料与动保：畜禽/水产饲料与疫苗兽药。",
    f"{L_FEED}-畜禽饲料": "猪禽饲料与饲料原料。",
    f"{L_FEED}-水产饲料": "水产饲料。",
    L_AGRI: "农资与农药：氮肥、磷复肥、农药与农资流通。",
    f"{L_AGRI}-氮肥": "尿素/合成氨等氮肥与煤化工配套。",
    f"{L_AGRI}-磷复肥": "磷肥、复合肥与磷化工。",
    f"{L_AGRI}-农药": "除草剂、杀虫杀菌剂与农药制剂。",
    f"{L_AGRI}-农资流通": "农资连锁、农药分销与农业综合服务。",
    L_MACH: "农机与农服：农机装备、农业机器人与综合服务。",
    f"{L_MACH}-农机装备": "拖拉机、收获机与农机具。",
    f"{L_MACH}-农业机器人与数字化": "农业机器人、数字农业与农服平台。",
    f"{L_MACH}-综合服务": "节水灌溉、供销社与农业环保等综合服务。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("大农业") or {}).keys())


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


def agri_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "大农业"]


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
        slots = agri_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "大农业"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"agri_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "大农业", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"agri_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "agri" / f"agri_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
