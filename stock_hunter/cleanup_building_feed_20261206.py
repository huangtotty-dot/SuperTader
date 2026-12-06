# -*- coding: utf-8 -*-
"""建材/瓷砖/饲料/炼化/添加剂归位（2026-12-06，第二批第四包 B）。

  · 化工里的管材/涂料/水泥/耐火 11 只 → 地产/建材与装饰；
  · 地产里的瓷砖/卫浴 9 只 → 轻工制造/家居家具-家居（申万口径）；
  · 大消费里的饲料 4 + 养殖 1 + 食用菌 1 → 大农业；
  · 化工里的炼化 4 只 → 石油/炼化与贸易-炼油化工；
  · 化工内错三级：香料/食品添加剂 6 只 → 精细化工-农化与添加剂；
  · 江南高纤（化纤）→ 化工-高分子材料-化学纤维；朗迪集团（空调风叶）→ 大消费-家电-白电。

用法：
    python stock_hunter/cleanup_building_feed_20261206.py            # dry-run
    python stock_hunter/cleanup_building_feed_20261206.py --apply
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
DESC_FP = ROOT / "config" / "concept_desc.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
MARK = "building_feed_cleanup_20261206"

EST = "地产"
LIGHT = "轻工制造"
AGRI = "大农业"
OIL = "石油"
CHEM = "化工"
CONSUMER = "大消费"

MOVES = {
    # 化工 → 地产/建材
    "000619": ("化工", EST, "建材与装饰-装修建材", "海螺新材：塑料型材"),
    "002372": ("化工", EST, "建材与装饰-装修建材", "伟星新材：塑管"),
    "002398": ("化工", EST, "建材与装饰-水泥与基础建材", "垒知集团：混凝土外加剂/水泥制品"),
    "002641": ("化工", EST, "建材与装饰-装修建材", "公元股份：塑管"),
    "301429": ("化工", EST, "建材与装饰-装修建材", "森泰股份：木塑建材"),
    "603737": ("化工", EST, "建材与装饰-装修建材", "三棵树：涂料"),
    "603856": ("化工", EST, "建材与装饰-装修建材", "东宏股份：塑管"),
    "920076": ("化工", EST, "建材与装饰-装修建材", "国亮新材：耐火材料"),
    "920191": ("化工", EST, "建材与装饰-装修建材", "瑞尔竞达：耐火材料"),
    "920580": ("化工", EST, "建材与装饰-装修建材", "科创新材：耐火材料"),
    "920792": ("化工", EST, "建材与装饰-装修建材", "东和新材：耐火材料"),
    # 地产 → 轻工/家居
    "001216": ("地产", LIGHT, "家居家具-家居", "华瓷股份：日用陶瓷"),
    "001386": ("地产", LIGHT, "家居家具-家居", "马可波罗：瓷砖"),
    "002162": ("地产", LIGHT, "家居家具-家居", "悦心健康：瓷砖/家居"),
    "002571": ("地产", LIGHT, "家居家具-家居", "德力股份：日用玻璃/家居"),
    "002798": ("地产", LIGHT, "家居家具-家居", "帝欧水华：瓷砖/卫浴"),
    "002918": ("地产", LIGHT, "家居家具-家居", "蒙娜丽莎：瓷砖"),
    "003012": ("地产", LIGHT, "家居家具-家居", "东鹏控股：瓷砖/卫浴"),
    "301588": ("地产", LIGHT, "家居家具-家居", "美新科技：塑木户外家居"),
    "603385": ("地产", LIGHT, "家居家具-家居", "惠达卫浴：卫浴"),
    # 大消费 → 大农业
    "001313": ("大消费", AGRI, "饲料与动保-水产饲料", "粤海饲料：水产饲料"),
    "603668": ("大消费", AGRI, "饲料与动保-水产饲料", "天马科技：水产饲料"),
    "001366": ("大消费", AGRI, "饲料与动保-畜禽饲料", "播恩集团：畜禽饲料"),
    "603151": ("大消费", AGRI, "饲料与动保-畜禽饲料", "邦基科技：畜禽饲料"),
    "301116": ("大消费", AGRI, "养殖-家禽", "益客食品：肉鸡养殖/加工"),
    "600883": ("大消费", AGRI, "种植与加工-果蔬菌类", "博闻科技：食用菌"),
    # 化工 → 石油
    "000637": ("化工", OIL, "炼化与贸易-炼油化工", "茂化实华：炼化"),
    "000985": ("化工", OIL, "炼化与贸易-炼油化工", "大庆华科：石化产品"),
    "002408": ("化工", OIL, "炼化与贸易-炼油化工", "齐翔腾达：石化深加工"),
    "002986": ("化工", OIL, "炼化与贸易-炼油化工", "宇新股份：石化深加工"),
    # 江南高纤 → 化工化纤
}

# 板块内三级修正：化工香料/添加剂、家电风叶
RETAG = {
    "300886": (CHEM, "精细化工-农化与添加剂", "华业香料：食品/饲料添加剂"),
    "301220": (CHEM, "精细化工-农化与添加剂", "亚香股份：香料"),
    "600873": (CHEM, "精细化工-农化与添加剂", "梅花生物：氨基酸/食品添加剂"),
    "688639": (CHEM, "精细化工-农化与添加剂", "华恒生物：氨基酸/添加剂"),
    "920016": (CHEM, "精细化工-农化与添加剂", "中草香料：香料"),
    "920422": (CHEM, "精细化工-农化与添加剂", "润普食品：食品添加剂"),
    "603726": (CONSUMER, "家电-白电", "朗迪集团：空调风叶/家电部件"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    bad = [(c, l3) for c, (_, _, l3, _) in MOVES.items() if l3 not in descs]
    bad += [(c, l3) for c, (_, l3, _) in RETAG.items() if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{bad[:5]}")
    audit = []
    for code, (src, board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        slots, first, moved = [], None, False
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat:
                continue
            if first is None:
                first = cat
            cons = _split(rec.get(f"concept{i}"))
            if cat == src:
                moved = True
                continue
            slots.append([cat, cons])
        if not moved:
            print(f"  ⏭ {code} {rec.get('name')} 不在{src}，跳过")
            continue
        l2 = l3.split("-")[0]
        hit = [s for s in slots if s[0] == board]
        if hit:
            for x in (l2, l3):
                if x not in hit[0][1]:
                    hit[0][1].append(x)
        elif first == src:
            slots.insert(0, [board, [l2, l3]])
        else:
            slots.append([board, [l2, l3]])
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        for idx, (cat, cons) in enumerate(slots, 1):
            new[f"category{idx}"] = cat
            new[f"concept{idx}"] = "|".join(cons)
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")
        alive = {c for c, _ in slots} | {x for _, cs in slots for x in cs}
        d = {k: v for k, v in (rec.get("concept_desc") or {}).items()
             if k.split("-")[0] in alive or k in alive}
        d.setdefault(l2, descs.get(l2, ""))
        d.setdefault(l3, descs.get(l3, ""))
        new["concept_desc"] = d
        rs = {k: v for k, v in (rec.get("concept_reason") or {}).items()
              if k.split("|")[0] in alive or k in alive}
        rs[f"{l2}|{l3}"] = f"{why}。原槽系 2026-12-05 自动填充（legacy 行业名关键词映射），2026-12-06 纠正。"
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": src, "to": f"{board}/{l3}", "why": why}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}", "why": why})
    for code, (board, l3, why) in RETAG.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            continue
        for i in range(1, 10):
            if rec.get(f"category{i}") != board:
                continue
            rec[f"concept{i}"] = f"{l3.split('-')[0]}|{l3}"
            d = dict(rec.get("concept_desc") or {})
            d.setdefault(l3.split("-")[0], descs.get(l3.split("-")[0], ""))
            d[l3] = descs.get(l3, d.get(l3, ""))
            rec["concept_desc"] = d
            rs = dict(rec.get("concept_reason") or {})
            rs[f"{l3.split('-')[0]}|{l3}"] = f"{why}（2026-12-06 修正三级）"
            rec["concept_reason"] = rs
            rec[MARK] = {"at": now, "to": f"{board}/{l3}", "why": why}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"),
                          "to": f"{board}/{l3}", "why": why})
            break
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_building_feed_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "building_feed_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
