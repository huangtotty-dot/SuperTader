# -*- coding: utf-8 -*-
"""大消费「食品饮料 / 商贸零售」二级拆分（2026-12-11）。

背景：owner 对照同花顺概念板块，指出笼统的「食品饮料」（123 只）、「商贸零售」（110 只）
二级太大、不够有针对性，应拆成同花顺式的细分概念。

拆分（改派，owner 明确要求；concept 成对写「二级|二级-三级」，旧三级提升/合并为新二级）：

  食品饮料 → 白酒(19) / 饮料与乳制品(36) / 食品加工与调味品(34) /
             休闲食品与烘焙(18) / 预制菜与保健食品(16)
  商贸零售 → 免税(9) / 跨境电商(11) / 百货与连锁(43) /
             批发与供应链(32) / 文化用品与农批(15)

只改「大消费」槽位里食品饮料/商贸零售的 concept 段；旅游酒店/宠物经济/服装化妆品/家电/
教育传媒等其它二级不动；主板块 category 不动；补 concept_desc。

用法：
    python stock_hunter/tag_consume_split_food_retail_20261211.py            # dry-run
    python stock_hunter/tag_consume_split_food_retail_20261211.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from collections import OrderedDict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261211"

# 旧三级 → (新二级, 新三级)
SPLIT = OrderedDict([
    # 食品饮料
    ("白酒", ("白酒", "白酒")),
    ("饮料", ("饮料与乳制品", "饮料")),
    ("乳制品", ("饮料与乳制品", "乳制品")),
    ("啤酒与其他酒", ("饮料与乳制品", "啤酒与其他酒")),
    ("调味品", ("食品加工与调味品", "调味品")),
    ("食品加工", ("食品加工与调味品", "食品加工")),
    ("休闲食品", ("休闲食品与烘焙", "休闲食品")),
    ("烘焙食品", ("休闲食品与烘焙", "烘焙食品")),
    ("预制菜", ("预制菜与保健食品", "预制菜")),
    ("保健食品", ("预制菜与保健食品", "保健食品")),
    # 商贸零售
    ("免税", ("免税", "免税")),
    ("跨境电商", ("跨境电商", "跨境电商")),
    ("百货零售", ("百货与连锁", "百货零售")),
    ("超市连锁", ("百货与连锁", "超市连锁")),
    ("专业连锁", ("百货与连锁", "专业连锁")),
    ("批发与供应链", ("批发与供应链", "批发与供应链")),
    ("文化用品", ("文化用品与农批", "文化用品")),
    ("农批市场", ("文化用品与农批", "农批市场")),
    # 文旅（旅游酒店拆分遗漏的少量票，如 300859 西域旅游 category3 槽）
    ("文旅", ("旅游酒店", "景区")),
])

OLD_L2 = {"食品饮料", "商贸零售"}

DESCS = {
    "白酒": "白酒：酱香、浓香、清香与地方酒。",
    "白酒-白酒": "白酒酿造与品牌运营。",
    "饮料与乳制品": "饮料、乳制品与啤酒。",
    "饮料与乳制品-饮料": "软饮料、功能饮料与饮用水。",
    "饮料与乳制品-乳制品": "液态奶、奶粉、奶酪与乳品加工。",
    "饮料与乳制品-啤酒与其他酒": "啤酒、黄酒、预调酒等。",
    "食品加工与调味品": "食品加工与调味品。",
    "食品加工与调味品-调味品": "酱油、醋、复合调味与酱腌。",
    "食品加工与调味品-食品加工": "肉制品、粮油、速冻与农副食品加工。",
    "休闲食品与烘焙": "休闲食品与烘焙。",
    "休闲食品与烘焙-休闲食品": "坚果、卤味、零食与糖果。",
    "休闲食品与烘焙-烘焙食品": "烘焙糕点、面包与代餐。",
    "预制菜与保健食品": "预制菜与保健食品。",
    "预制菜与保健食品-预制菜": "预制菜、调理食品与中央厨房。",
    "预制菜与保健食品-保健食品": "功能性食品、膳食补充与药食同源。",
    "免税": "免税：免税店与免税零售。",
    "免税-免税": "离岛免税、市内免税与口岸免税。",
    "跨境电商": "跨境电商：跨境出口与进口零售。",
    "跨境电商-跨境电商": "跨境电商平台、卖家与供应链服务。",
    "百货与连锁": "百货零售、超市与专业连锁。",
    "百货与连锁-百货零售": "百货商场与购物中心。",
    "百货与连锁-超市连锁": "超市、便利店与生鲜连锁。",
    "百货与连锁-专业连锁": "家电、药店、珠宝等专业连锁零售。",
    "批发与供应链": "批发与供应链：商品批发与供应链服务。",
    "批发与供应链-批发与供应链": "大宗商品、消费品批发与供应链管理。",
    "文化用品与农批": "文化用品与农批市场。",
    "文化用品与农批-文化用品": "文具、办公用品与体育文化用品。",
    "文化用品与农批-农批市场": "农产品批发市场。",
    "旅游酒店": "旅游酒店：景区、酒店、旅行社、演艺与文旅餐饮。",
    "旅游酒店-景区": "自然/人文景区与主题公园运营。",
}


def remap_seg(seg):
    """重写单个 concept 段。返回新段（可能多条，因为纯二级段要映射到新二级）。"""
    seg = seg.strip()
    if not seg:
        return []
    l2 = seg.split("-")[0]
    if l2 not in OLD_L2:
        return [seg]
    if "-" not in seg:
        # 纯二级段（如"食品饮料"）：无法确定新二级，丢弃（由三级段补齐）
        return []
    l3 = seg.split("-", 1)[1]
    new_l2, new_l3 = SPLIT.get(l3, (None, None))
    if new_l2 is None:
        raise RuntimeError(f"未映射的三级：{l3}（段 {seg}）")
    return [new_l2, f"{new_l2}-{new_l3}"]


def big_consume_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "大消费"]


def apply_split(data, dry=True):
    audit = []
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        slots = big_consume_slots(rec)
        if not slots:
            continue
        slot = slots[0]
        con = str(rec.get(f"concept{slot}") or "")
        segs = [s for seg in con.split("|") for s in remap_seg(seg)]
        # 去重保序
        seen = set()
        new_segs = []
        for s in segs:
            if s and s not in seen:
                seen.add(s)
                new_segs.append(s)
        new_con = "|".join(new_segs)
        if new_con == con:
            continue
        rec[f"concept{slot}"] = new_con
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for s in new_segs:
            if s in DESCS and s not in desc:
                desc[s] = DESCS[s]
        rec[f"consume_split_food_retail_{DATE}"] = "1"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "old": con, "new": new_con})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"consume_split_food_retail_{DATE}_{time.strftime('%H%M%S')}.json"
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
    audit = apply_split(data, dry=not args.apply)
    print(f"改动 {len(audit)} 只")
    for a in audit[:60]:
        print(f"  {a['code']} {a['name']}: {a['old']} → {a['new']}")
    if len(audit) > 60:
        print(f"  ... 共 {len(audit)} 只")
    out = ROOT / "t_io" / "validation" / "consume_split_food_retail" / f"audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
