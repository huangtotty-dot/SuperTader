# -*- coding: utf-8 -*-
"""从「机器人」一级板块拆出「工业母机」独立一级板块（2026-12-28，owner 指示）。

背景：人形机器人/机器人板块掺杂大量工业母机（机床/刀具/数控系统）标的，需把工业母机
拆成独立一级板块。判定坚持「主营/产品」而非仅关键词：
  · 机床整机/数控系统：CNC 机床、加工中心、磨床、锻压成形机床、数控系统/控制、五轴加工中心；
  · 刀具/磨具：数控硬质合金刀具、超硬刀具、精密量刃具；
  · 排除：机器人本体/关节/减速器/丝杠、自动化产线集成、物流/3C/显示/焊接/点胶等专用设备
    （这些仍留在「机器人」板块，不因带“工业母机”概念标签就迁出）。

迁移规则（只动相关槽位）：
  · 删掉 category=机器人 槽（含其中 concept），新增一级板块「工业母机」排在第 1 槽；
  · 其它非机器人二级槽（如低空经济/半导体）保留并顺延；
  · concept 统一写 `智能装备与机床|智能装备与机床-机床`，legacy category/concept 镜像首槽；
  · 写 concept_reason、industrial_machine_tool_tier/reason/tagged_at 留痕；
  · 同步 config/board_overrides.json 中迁出股票的兜底映射；备份 watchlist；
  · 审计写 t_io/validation/unclassified/industrial_machine_tool_split_20261228.json。

用法：
    python stock_hunter/split_industrial_machine_tool_20261228.py            # dry-run
    python stock_hunter/split_industrial_machine_tool_20261228.py --apply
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
OV_FP = ROOT / "config" / "board_overrides.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
SOURCE = "机器人"
TARGET = "工业母机"
CONCEPT = "智能装备与机床|智能装备与机床-机床"
MARK = "industrial_machine_tool_20261228"

# code: (name, tier, reason)
TARGETS = {
    # ── 机床整机 / 加工中心 / 数控系统 ──
    "000410": ("沈阳机床", "A", "金属切削机床整机（车床/镗床/加工中心），通用设备-机床工具。"),
    "000837": ("秦川机床", "A", "中国机床工具龙头（齿轮磨床/螺纹磨床等）；同时布局机器人关节减速器，机床为主业。"),
    "002122": ("汇洲智能", "A", "通用设备/机床工具，主营数控机床。"),
    "002248": ("华东数控", "A", "机床工具，数控机床/加工中心。"),
    "002520": ("日发精机", "A", "通用设备/机床工具，数控机床/柔性制造线；另有低空经济槽保留。"),
    "002559": ("亚威股份", "A", "通用设备/机床工具，金属成形机床/激光切割/折弯机。"),
    "002903": ("宇环数控", "A", "通用设备/机床工具，数控磨削/拉削机床；半导体设备槽保留。"),
    "300083": ("创世纪", "A", "国内数控机床领先企业，3C 钻铣加工中心单项冠军。"),
    "300161": ("华中数控", "A", "通用设备/机床工具，数控系统与高档数控机床。"),
    "300508": ("维宏股份", "A", "数控/工业运动控制系统（雕刻/切割/机床控制系统）。"),
    "300809": ("华辰装备", "A", "机床工具，高端精密磨削装备（轧辊磨床等）。"),
    "301603": ("乔锋智能", "A", "通用设备/机床工具，数控机床研发生产销售。"),
    "601882": ("海天精工", "A", "机床工具，数控机床/加工中心。"),
    "603088": ("宁波精达", "A", "机床工具，精密成形/高速冲压机床。"),
    "688188": ("柏楚电子", "A", "激光切割控制系统/运动控制（切割机床核心控制）。"),
    "688305": ("科德数控", "A", "机床工具，五轴联动数控机床与高档数控系统。"),
    "688558": ("国盛智科", "A", "通用设备/机床工具，数控机床与智能自动化线。"),
    "688577": ("浙海德曼", "A", "机床工具，数控车床/车削中心。"),
    "688697": ("纽威数控", "A", "机床工具，数控机床。"),
    "688827": ("钶锐锶", "A", "机床工具，五轴加工中心。"),
    # ── 刀具 / 磨具 / 精密量刃具 ──
    "300488": ("恒锋工具", "B", "精密刀具/量刃具（机床工具耗材）。"),
    "301677": ("欣兴工具", "B", "孔加工/硬质合金刀具（机床工具）。"),
    "688028": ("沃尔德", "B", "超硬刀具/超硬材料切削工具。"),
    "688059": ("华锐精密", "B", "硬质合金数控刀具。"),
    "688257": ("新锐股份", "B", "硬质合金及工具。"),
    "688308": ("欧科亿", "B", "数控刀具与硬质合金制品。"),
}

# 保留在机器人板块的边界标的（有工业母机标签/机床业务，但机器人链是核心；显式留档）
KEEP_IN_ROBOT = {
    "300503": "昊志机电：主轴/转台（机床）与减速器/关节模组（机器人）双属性，当前主概念为机器人关节模组，保留机器人。",
    "300607": "拓斯达：工业机器人/人形机器人本体为主，数控机床仅为业务之一，保留机器人。",
    "300780": "德恩精工：工业机器人本体+机械传动为主，数控机床为辅，保留机器人。",
    "002046": "国机精工：轴承/磨具磨料（含工磨具）与机器人轴承/减速器，机器人链保留。",
    "603015": "弘讯科技：塑料机械自动控制系统（非金属切削机床），保留机器人。",
    "603370": "华新精科：电机铁芯/精密冲压模具（非机床整机），保留机器人。",
    "603638": "艾迪精密：液压破碎锤/液压件 + 机器人丝杠/减速器第二曲线，保留机器人。",
    "688320": "禾川科技：伺服系统/工控（机器人+机床共用），机器人伺服链保留。",
    "002892": "科力尔：电机/驱控（机器人电机链），保留机器人。",
    "002031": "巨轮智能：轮胎模具+RV减速器（机器人核心零部件），保留机器人。",
    "001306": "夏厦精密：精密齿轮/减速器（机器人传动），保留机器人。",
    "301261": "恒工精密：精密机加工件/铸铁件（机器人减速器零部件），保留机器人。",
    "920578": "巨能股份：工业机器人/自动化生产线/智能工厂，保留机器人。",
    "603895": "天永智能：汽车动力总成自动化装配/焊装线集成（机器人集成），非机床整机，保留机器人。",
    "300836": "佰奥智能：智能制造自动化装备（3C/电子），非机床整机，保留机器人。",
    "301199": "迈赫股份：智能自动化产线集成，非机床整机，保留机器人。",
    "301312": "智立方：3C/半导体自动化设备，非机床整机，保留机器人。",
    "301512": "智信精密：苹果链自动化设备/线体/夹治具，非机床整机，保留机器人。",
    "688218": "江苏北人：机器人焊接/装配系统集成，保留机器人。",
    "688306": "均普智能：自动化集成+具身机器人，保留机器人。",
    "688648": "中邮科技：物流分拣设备，非机床，保留机器人。",
    "603082": "北自科技：智能物流系统集成，非机床，保留机器人。",
    "600215": "派斯林：汽车工业自动化产线集成，保留机器人。",
    "688646": "逸飞激光：激光焊接/装配自动化设备，非金属切削机床，保留机器人。",
    "688162": "巨一科技：新能源汽车自动化装配/测试线，保留机器人。",
    "688125": "安达智能：点胶/自动化设备，保留机器人。",
    "603203": "快克智能：精密焊接/自动化设备，非机床整机，保留机器人。",
    "920156": "海昌智能：自动化设备/线体，保留机器人。",
}


def next_slot(rec):
    used = [i for i in range(1, 10) if str(rec.get(f"category{i}", "") or "").strip()]
    return (max(used) + 1) if used else 1


def _slots(rec):
    out = []
    for i in range(1, 10):
        cat = str(rec.get(f"category{i}", "") or "").strip()
        if cat:
            out.append((cat, str(rec.get(f"concept{i}", "") or "").strip()))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    ov = json.loads(OV_FP.read_text(encoding="utf-8")) if OV_FP.exists() else {}
    errors = []
    for code, (name, tier, reason) in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            errors.append(f"不在 watchlist: {code} {name}")
            continue
        if rec.get("name") != name:
            errors.append(f"名称不符: {code} expect={name} actual={rec.get('name')}")
        if not any(cat == SOURCE for cat, _ in _slots(rec)):
            errors.append(f"当前不在 {SOURCE} 板块: {code} {name} slots={_slots(rec)}")
    if errors:
        raise SystemExit("校验失败：\n" + "\n".join(errors))

    now = time.strftime("%Y-%m-%d %H:%M:%S")
    changes = []
    for code, (name, tier, reason) in sorted(TARGETS.items()):
        rec = dict(data[code])
        before = _slots(rec)
        rest = [(c, con) for c, con in before if c != SOURCE]
        new_slots = [(TARGET, CONCEPT)] + rest
        new = dict(rec)
        for k in list(new):
            if (k.startswith("category") and k[8:].isdigit()) or (k.startswith("concept") and k[7:].isdigit()):
                new.pop(k, None)
        for n, (cat, con) in enumerate(new_slots, 1):
            new[f"category{n}"] = cat
            new[f"concept{n}"] = con
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")
        new.setdefault("concept_reason", {})[CONCEPT] = f"{name}：{reason}"
        new.setdefault("concept_desc", {})
        for k in ("智能装备与机床", "智能装备与机床-机床"):
            if descs.get(k):
                new["concept_desc"].setdefault(k, descs[k])
        new["industrial_machine_tool_tier"] = tier
        new["industrial_machine_tool_reason"] = reason
        new["industrial_machine_tool_tagged_at"] = "2026-12-28"
        new[MARK] = {"at": now, "from": SOURCE, "to": TARGET, "before_slots": [list(x) for x in before]}
        new["updated_at"] = now
        data[code] = new
        changes.append({"code": code, "name": name, "tier": tier,
                        "before": [list(x) for x in before], "after": [list(x) for x in new_slots],
                        "reason": reason})
        print(f"迁移 {code} {name} [{tier}] {before} -> {new_slots}")

    descs["工业母机"] = "金属切削/成形机床、数控系统、刀具磨具及精密加工装备产业链（从机器人板块拆出）。"
    if not args.apply:
        print(f"\n合计 {len(changes)} 只；dry-run 未写盘（--apply 才写）")
        return

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / time.strftime("watchlist_before_industrial_machine_tool_%Y%m%d_%H%M%S.json")
    shutil.copy2(WL, bak)
    bak_desc = BACKUP_DIR / time.strftime("concept_desc_before_industrial_machine_tool_%Y%m%d_%H%M%S.json")
    shutil.copy2(DESC_FP, bak_desc)
    WL.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    # 兜底映射同步（只更新已迁出代码）
    mp = ov.get("map") if isinstance(ov, dict) else None
    if isinstance(mp, dict):
        updated = 0
        for code in TARGETS:
            if code in mp:
                mp[code] = TARGET
                updated += 1
        ov["generated_at"] = now
        OV_FP.write_text(json.dumps(ov, ensure_ascii=False, indent=1), encoding="utf-8")
    else:
        updated = 0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    audit = {"at": now, "owner": "拆出工业母机一级板块", "from": SOURCE, "to": TARGET,
             "concept": CONCEPT, "n_moved": len(changes), "moved": changes,
             "keep_in_robot_boundary": KEEP_IN_ROBOT, "backup": str(bak),
             "overrides_updated": updated}
    (OUT_DIR / "industrial_machine_tool_split_20261228.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写盘 {len(changes)} 只；备份 {bak}；兜底映射更新 {updated} 条；审计 {OUT_DIR / 'industrial_machine_tool_split_20261228.json'}")


if __name__ == "__main__":
    main()
