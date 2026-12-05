# -*- coding: utf-8 -*-
"""金融板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。金融 107 只原来 11 个扁平标签：
券商 ~48、金融IT 25、多元金融 ~21、金融央企 8、期货 4、创投 3、银行 2、保险 1 …
本次重组为 **4 个二级 / 13 个三级**：

  券商与期货（53）: 头部综合券商 12 / 中型全国券商 19 / 区域与特色券商 18 / 期货 4
  银行（4）: 国有与股份制银行 2 / 城农商行 2
  保险（4）: 寿险 2 / 财险与综合保险 2
  金融科技（25）: 行情与证券软件 4 / 银行IT与金融软件 12 / 支付认证与财税 9
  多元金融（21）: 金融控股平台 10 / 租赁与信托 4 / 创投与资产管理 6 / 其他多元 1

分类依据：主营 + 东财 F10 行业（`tmp/fin_em_boards.json`：证券Ⅱ/银行Ⅱ-国有大型银行/
股份制银行/城商行/农商行、保险Ⅱ、多元金融-金融控股/租赁/信托/资产管理/期货）。
券商按体量与属地拆三层，避免一个「券商」组 48 只。

规则（沿用「只增不改」）：只改**金融槽**（category=金融）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为金融）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_fin_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_fin_hierarchy_20261205.py --apply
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

L_SEC = "券商与期货"
L_BANK = "银行"
L_INS = "保险"
L_FINT = "金融科技"
L_DIV = "多元金融"

GROUPS = OrderedDict([
    (L_SEC, OrderedDict([
        ("头部综合券商", "600030,601688,601211,601881,600999,000776,601066,601995,"
                    "000166,600958,002736,601788"),
        ("中型全国券商", "000728,000750,000783,002500,002673,600109,600369,600909,"
                    "600918,601377,601555,601878,601901,600155,000686,002939,"
                    "601456,601696,600061"),
        ("区域与特色券商", "000712,002670,002797,002926,002945,600095,600621,600864,"
                     "600906,601059,601099,601136,601162,601198,601236,601375,"
                     "601990,601108"),
        ("期货", "001236,002961,600927,603093"),
    ])),
    (L_BANK, OrderedDict([
        ("国有与股份制银行", "601988,601998"),
        ("城农商行", "002958,600928"),
    ])),
    (L_INS, OrderedDict([
        ("寿险", "601628,601336"),
        ("财险与综合保险", "601319,601601"),
    ])),
    (L_FINT, OrderedDict([
        ("行情与证券软件", "300033,300059,300803,688318"),
        ("银行IT与金融软件", "000555,000948,002657,002987,300348,300674,301236,"
                        "600446,600570,603383,603927,920799"),
        ("支付认证与财税", "003040,300085,300542,300561,300579,920592,301153,603171,"
                      "300399"),
    ])),
    (L_DIV, OrderedDict([
        ("金融控股平台", "000617,002423,000958,000987,600120,600390,600517,600643,"
                    "600318,600830"),
        ("租赁与信托", "000415,600901,000563,600816"),
        ("创投与资产管理", "000532,000567,000935,300688,600053,600783"),
        ("其他多元", "002647"),
    ])),
])

DESCS = {
    L_SEC: "券商与期货：按体量/属地分层的证券公司、期货公司。",
    f"{L_SEC}-头部综合券商": "头部综合类券商（全牌照、机构与财富管理）。",
    f"{L_SEC}-中型全国券商": "中型全国性券商。",
    f"{L_SEC}-区域与特色券商": "区域性券商与特色/参股券商平台。",
    f"{L_SEC}-期货": "期货公司。",
    L_BANK: "银行：国有大型银行、股份制银行与城农商行。",
    f"{L_BANK}-国有与股份制银行": "国有大型银行与股份制银行。",
    f"{L_BANK}-城农商行": "城商行与农商行。",
    L_INS: "保险：寿险、财险与综合保险集团。",
    f"{L_INS}-寿险": "寿险公司。",
    f"{L_INS}-财险与综合保险": "财险与综合保险集团。",
    L_FINT: "金融科技：行情软件、银行 IT、支付认证与财税。",
    f"{L_FINT}-行情与证券软件": "行情终端、证券交易软件与互联网券商。",
    f"{L_FINT}-银行IT与金融软件": "银行核心系统、证券/保险 IT 与金融软件。",
    f"{L_FINT}-支付认证与财税": "支付终端、电子认证、财税与信创。",
    L_DIV: "多元金融：金控、租赁信托、创投与资管。",
    f"{L_DIV}-金融控股平台": "央企/地方国资金融控股平台。",
    f"{L_DIV}-租赁与信托": "融资租赁与信托公司。",
    f"{L_DIV}-创投与资产管理": "创投、AMC 与资产管理。",
    f"{L_DIV}-其他多元": "其他多元金融。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("金融") or {}).keys())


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


def fin_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "金融"]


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
        slots = fin_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "金融"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"fin_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "金融", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"fin_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "fin" / f"fin_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
