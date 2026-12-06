# -*- coding: utf-8 -*-
"""芯片/通信/汽车件回位（2026-12-06，第二批第三包）。

三组串板（东财三级行业链核对）：
  1. AI应用里的 8 只芯片设计 + 消费电子里的 5 只芯片 → 半导体；
  2. 消费电子里的 12 只通信设备 → 光通信（佳讯飞鸿=铁路通信 → 新三级轨交装备）；
     消费电子里的 9 只汽车电子/两轮 → 汽车；
  3. 化工里的 12 只轮胎/汽车件 → 汽车。

用法：
    python stock_hunter/cleanup_semi_comm_auto_20261206.py            # dry-run
    python stock_hunter/cleanup_semi_comm_auto_20261206.py --apply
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
MARK = "semi_comm_auto_cleanup_20261206"

SEMI = "半导体"
OPT = "光通信"
AUTO = "汽车"
RAIL = "重型与搬运装备-轨交装备"

# code: (源板块, 目标板块, 三级, 理由)
MOVES = {
    # ① 芯片 → 半导体
    "688061": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "灿瑞科技：模拟芯片"),
    "688130": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "晶华微：模拟芯片"),
    "688173": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "希荻微：电源管理芯片"),
    "688391": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "钜泉科技：电能计量芯片"),
    "688699": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "明微电子：LED 驱动芯片"),
    "688279": ("AI应用", SEMI, "芯片设计-模拟与电源管理", "峰岹科技：电机驱动芯片"),
    "688252": ("AI应用", SEMI, "芯片设计-显示驱动芯片", "天德钰：显示驱动芯片"),
    "688589": ("AI应用", SEMI, "芯片设计-射频与通信芯片", "力合微：电力线通信芯片"),
    "688209": ("消费电子", SEMI, "芯片设计-模拟与电源管理", "英集芯：电源管理芯片"),
    "688512": ("消费电子", SEMI, "芯片设计-射频与通信芯片", "慧智微：射频前端芯片"),
    "688653": ("消费电子", SEMI, "芯片设计-射频与通信芯片", "康希通信：WiFi 射频芯片"),
    "688790": ("消费电子", SEMI, "芯片设计-射频与通信芯片", "昂瑞微：射频芯片"),
    "688689": ("消费电子", SEMI, "功率半导体-功率器件与模块", "银河微电：分立器件"),
    # ② 通信设备 → 光通信（佳讯飞鸿 → 轨交装备）
    "300565": ("消费电子", OPT, "光连接与配套-光连接器", "科信技术：光配线/通信机柜"),
    "603803": ("消费电子", OPT, "设备与工程-设备与工程服务", "瑞斯康达：光接入设备"),
    "688618": ("消费电子", OPT, "设备与工程-设备与工程服务", "三旺通信：工业以太网设备"),
    "688080": ("消费电子", OPT, "设备与工程-设备与工程服务", "映翰通：工业物联网网关"),
    "300638": ("消费电子", OPT, "设备与工程-设备与工程服务", "广和通：无线通信模组"),
    "688159": ("消费电子", OPT, "设备与工程-设备与工程服务", "有方科技：物联网模组"),
    "300590": ("消费电子", OPT, "设备与工程-设备与工程服务", "移为通信：物联网终端"),
    "300711": ("消费电子", OPT, "设备与工程-设备与工程服务", "广哈通信：指挥调度通信"),
    "688592": ("消费电子", OPT, "设备与工程-设备与工程服务", "司南导航：北斗导航设备"),
    "300414": ("消费电子", OPT, "设备与工程-设备与工程服务", "中光防雷：通信防雷"),
    "300615": ("消费电子", OPT, "光连接与配套-光连接器", "欣天科技：射频连接器件"),
    "920296": ("消费电子", OPT, "光纤光缆-光缆", "文峰光电：通信线缆"),
    "300213": ("消费电子", "通用机械", RAIL, "佳讯飞鸿：铁路通信调度"),
    # ③ 汽车电子/两轮 → 汽车
    "001285": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "瑞立科密：汽车电控制动"),
    "002766": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "索菱股份：车载电子"),
    "002906": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "华阳集团：汽车电子/座舱"),
    "002937": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "兴瑞科技：汽车电子结构件"),
    "603023": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "威帝股份：客车电子"),
    "603293": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "埃泰克：汽车电子"),
    "603390": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "通达电气：客车电气"),
    "688533": ("消费电子", AUTO, "汽车电子与安全-电子电气与座舱", "上声电子：车载声学"),
    "689009": ("消费电子", AUTO, "整车与摩托-摩托与设计", "九号公司：电动两轮/平衡车"),
    # ④ 轮胎/汽车件 → 汽车
    "000589": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "贵州轮胎：轮胎"),
    "601058": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "赛轮轮胎：轮胎"),
    "601163": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "三角轮胎：轮胎"),
    "600469": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "风神股份：轮胎"),
    "601500": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "通用股份：轮胎"),
    "600182": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "S佳通：轮胎"),
    "601966": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "玲珑轮胎：轮胎"),
    "603049": ("化工", AUTO, "车轮轮胎与压铸-轮胎与钢圈", "中策橡胶：轮胎"),
    "300375": ("化工", AUTO, "发动机与热管理-热管理与管路", "鹏翎股份：汽车胶管"),
    "301233": ("化工", AUTO, "底盘与传动-底盘结构", "盛帮股份：汽车密封件"),
    "688021": ("化工", AUTO, "发动机与热管理-发动机零部件", "奥福科技：蜂窝陶瓷载体"),
    "688737": ("化工", AUTO, "发动机与热管理-发动机零部件", "中自科技：尾气催化剂"),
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
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_semi_comm_auto_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "semi_comm_auto_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
