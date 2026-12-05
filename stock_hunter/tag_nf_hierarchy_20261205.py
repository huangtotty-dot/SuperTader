# -*- coding: utf-8 -*-
"""有色金属板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。有色金属 93 只原来 24 个扁平标签：黄金_珠宝连锁 14、黄金_金矿 12、钨 6、铜 3、铝 3、
黄金_伴生金矿 3、锡 3、稀土 2、镓 2、锗 2、黄金_回收 2 … 另有铜|黄金 混标签。
本次重组为 **4 个二级 / 16 个三级**：

  贵金属（35）: 黄金矿山 12 / 白银 3 / 黄金冶炼与回收 4 / 伴生金 2 / 珠宝连锁 14
  工业金属（28）: 铜 14 / 铝 9 / 铅锌 3 / 锡 2
  稀有金属（22）: 钨 6 / 稀土 3 / 镓锗 6 / 钛锆铌镁 5 / 锑 2
  其他材料与配套（8）: 金属新材料 3 / 贸易与配套 5

分类依据：主营 + 东财 F10 行业（`tmp/nf_em_boards.json`：贵金属-黄金/白银、工业金属-铜/铝/铅锌、
小金属-钨/稀土/锑、饰品-钟表珠宝等）。

规则（沿用「只增不改」）：只改**有色金属槽**（category=有色金属）的 concept；其它板块
槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为有色金属）。concept 形如
`二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_nf_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_nf_hierarchy_20261205.py --apply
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

L_PM = "贵金属"
L_IM = "工业金属"
L_RARE = "稀有金属"
L_OTH = "其他材料与配套"

GROUPS = OrderedDict([
    (L_PM, OrderedDict([
        ("黄金矿山", "000506,000975,001337,002155,002237,300139,600489,600547,600988,"
                  "601069,600490,601212"),
        ("白银", "000426,000603,002716"),
        ("黄金冶炼与回收", "600459,600531,301500,600961"),
        ("伴生金", "600170,603077"),
        ("珠宝连锁", "000017,000025,002345,002574,002721,002867,300945,301177,"
                  "600612,600655,600916,603900,605599,600987"),
    ])),
    (L_IM, OrderedDict([
        ("铜", "000630,000737,000878,002295,600255,600362,600711,601168,601390,"
               "601899,603979,603993,000688,000923"),
        ("铝", "002160,002333,002379,002578,002824,002988,600219,603978,605208"),
        ("铅锌", "000060,000758,600497"),
        ("锡", "000960,600301"),
    ])),
    (L_RARE, OrderedDict([
        ("钨", "000657,002378,002842,600549,601890,001203"),
        ("稀土", "000831,300835,600259"),
        ("镓锗", "000510,002176,002428,002738,002756,600868"),
        ("钛锆铌镁", "000962,002182,603838,920071,603663"),
        ("锑", "000751,601020"),
    ])),
    (L_OTH, OrderedDict([
        ("金属新材料", "603045,603124"),
        ("贸易与配套", "600822,600969,600281,603688,601123,001360"),
    ])),
])

DESCS = {
    L_PM: "贵金属：黄金矿山、白银、冶炼回收与珠宝零售。",
    f"{L_PM}-黄金矿山": "金矿采选与黄金资源。",
    f"{L_PM}-白银": "白银采选与冶炼。",
    f"{L_PM}-黄金冶炼与回收": "黄金冶炼、精炼与再生回收。",
    f"{L_PM}-伴生金": "铜铅锌冶炼副产伴生金。",
    f"{L_PM}-珠宝连锁": "黄金珠宝品牌与连锁零售。",
    L_IM: "工业金属：铜、铝、铅锌与锡。",
    f"{L_IM}-铜": "铜矿采选、冶炼与铜加工。",
    f"{L_IM}-铝": "电解铝、铝加工与铝材。",
    f"{L_IM}-铅锌": "铅锌矿采选与冶炼。",
    f"{L_IM}-锡": "锡矿采选与锡加工。",
    L_RARE: "稀有金属：钨、稀土、镓锗、钛锆铌镁与锑。",
    f"{L_RARE}-钨": "钨矿、APT 与硬质合金。",
    f"{L_RARE}-稀土": "稀土开采、分离与永磁材料。",
    f"{L_RARE}-镓锗": "镓、锗等稀散金属与锂盐副产。",
    f"{L_RARE}-钛锆铌镁": "钛、锆、钽铌与镁等稀有金属。",
    f"{L_RARE}-锑": "锑矿采选与锑品。",
    L_OTH: "其他材料与配套：金属新材料与贸易物流。",
    f"{L_OTH}-金属新材料": "铜基/银基等金属新材料。",
    f"{L_OTH}-贸易与配套": "有色贸易、物流与其他配套。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get("有色金属") or {}).keys())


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


def nf_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "有色金属"]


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
        slots = nf_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "有色金属"
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"nf_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": "有色金属", "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"nf_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    out = ROOT / "t_io" / "validation" / "nf" / f"nf_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
