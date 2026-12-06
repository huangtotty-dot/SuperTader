# -*- coding: utf-8 -*-
"""电力板块串板清理（2026-12-06，第二批第二包）。

背景：12-05 自动填充把东财一级「电气机械和器材制造业」整批映射到
`电力/电网设备-开关与成套设备`（91 只），其中混入家电 12、LED 4、电池 7、
光伏 8、电机 5、水表 2、农药 1 等非电网主业。本脚本按东财三级行业链 + 主营迁出：

  · 家电 12 → 大消费/家电（白电/厨电/小家电/个护）
  · LED 4 → 消费电子/LED与照明（照明应用/LED芯片与封装）
  · 电池 7 → 电池/电池制造；光伏 8 → 光伏（辅材/电池组件/硅料硅片/设备）
  · 电机 5 + 工控 3 + 微特电机 1 → 机器人（电机/电控/自动化）
  · 水表 2 → 环保与公用/水务与公用；农药 1 → 大农业/农资与农药
  · 制冷/工具各 1 → 通用机械
  · 板块内错三级 5 只（西子洁能/上海电气 → 发电设备；英可瑞/绿能慧充/
    高特电子 → 电力电子与电源）

用法：
    python stock_hunter/cleanup_power_20261206.py            # dry-run
    python stock_hunter/cleanup_power_20261206.py --apply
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
MARK = "power_cleanup_20261206"
SRC = "电力"

CONSUMER = "大消费"
CE = "消费电子"
BAT = "电池"
PV = "光伏"
ROBOT = "机器人"
ENV = "环保与公用"
AGRI = "大农业"
GM = "通用机械"

MOVES = {
    # 家电
    "001387": (CONSUMER, "家电-白电", "雪祺电气：商用冷藏/冷冻柜"),
    "002543": (CONSUMER, "家电-厨电", "万和电气：热水器/厨卫电器"),
    "002677": (CONSUMER, "家电-厨电", "浙江美大：集成灶"),
    "002705": (CONSUMER, "家电-小家电", "新宝股份：小家电 ODM"),
    "300247": (CONSUMER, "家电-个护电器", "融捷健康：按摩/个护电器"),
    "300272": (CONSUMER, "家电-小家电", "开能健康：净水/清洁小家电"),
    "301332": (CONSUMER, "家电-小家电", "德尔玛：清洁小家电"),
    "600854": (CONSUMER, "家电-白电", "春兰股份：空调"),
    "600983": (CONSUMER, "家电-白电", "惠而浦：冰洗白电"),
    "603075": (CONSUMER, "家电-白电", "热威股份：电加热元件（家电）"),
    "603551": (CONSUMER, "家电-厨电", "奥普科技：浴霸/集成灶"),
    "688793": (CONSUMER, "家电-个护电器", "倍轻松：按摩仪"),
    # LED/照明
    "000541": (CE, "LED与照明-照明应用", "佛山照明：照明灯具"),
    "300625": (CE, "LED与照明-照明应用", "三雄极光：照明灯具"),
    "603515": (CE, "LED与照明-照明应用", "欧普照明：照明灯具"),
    "002745": (CE, "LED与照明-LED芯片与封装", "木林森：LED 封装"),
    # 电池
    "001283": (BAT, "电池制造-消费与小型电池", "豪鹏科技：消费类锂电池"),
    "300207": (BAT, "电池制造-动力与储能电池", "欣旺达：动力/储能电池"),
    "301327": (BAT, "电池制造-消费与小型电池", "华宝新能：便携储能"),
    "600478": (BAT, "电池制造-动力与储能电池", "科力远：镍氢/锂电"),
    "601311": (BAT, "电池制造-消费与小型电池", "骆驼股份：起动电池"),
    "688345": (BAT, "电池制造-消费与小型电池", "博力威：轻型动力锂电池"),
    "688819": (BAT, "电池制造-动力与储能电池", "天能股份：铅酸/锂电"),
    # 光伏
    "300345": (PV, "硅料与硅片", "华民股份：硅片"),
    "301266": (PV, "辅材与结构-其他辅材", "宇邦新材：光伏焊带"),
    "301278": (PV, "辅材与结构-其他辅材", "快可电子：光伏接线盒"),
    "600732": (PV, "电池与组件-电池片与组件", "爱旭股份：光伏电池片"),
    "601908": (PV, "硅料与硅片", "京运通：硅片/设备"),
    "688032": (PV, "设备-组件与通用设备", "禾迈股份：微型逆变器"),
    "688348": (PV, "设备-组件与通用设备", "昱能科技：微型逆变器"),
    "688408": (PV, "辅材与结构-其他辅材", "中信博：光伏支架"),
    # 电机/工控
    "000922": (ROBOT, "电机电控与感知-电机", "佳电股份：工业电机"),
    "002576": (ROBOT, "电机电控与感知-电机", "通达动力：电机定转子"),
    "002801": (ROBOT, "电机电控与感知-电机", "微光股份：微特电机"),
    "603489": (ROBOT, "电机电控与感知-电机", "八方股份：电踏车驱动电机"),
    "603819": (ROBOT, "电机电控与感知-电机", "神力股份：电机定转子"),
    "300032": (ROBOT, "电机电控与感知-电机", "金龙机电：微特电机"),
    "002184": (ROBOT, "智能装备与机床-自动化", "海得控制：工业自动化"),
    "688395": (ROBOT, "电机电控与感知-电控", "正弦电气：变频器"),
    "603583": (ROBOT, "电机电控与感知-电控", "捷昌驱动：线性驱动/电动推杆"),
    # 水表 / 农药 / 制冷 / 工具
    "300066": (ENV, "环保与水务-水务与公用", "三川智慧：智能水表"),
    "301006": (ENV, "环保与水务-水务与公用", "迈拓股份：智能水表"),
    "002513": (AGRI, "农资与农药-农药", "蓝丰生化：农药"),
    "001237": (GM, "压缩与通风-压缩机", "惠康科技：商用制冷设备"),
    "002026": (GM, "基础件与工具-工具与模具", "山东威达：电动工具/换电"),
}

RETAG = {
    "002534": ("发电设备与工程-发电整机与辅机", "西子洁能：余热锅炉/火电设备"),
    "601727": ("发电设备与工程-发电整机与辅机", "上海电气：发电成套设备"),
    "300713": ("电力电子与电源-高压直流与充电", "英可瑞：充电电源"),
    "600212": ("电力电子与电源-高压直流与充电", "绿能慧充：充电桩"),
    "301669": ("电力电子与电源-储能系统与PCS", "高特电子：BMS/储能"),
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
    bad = [(c, l3) for c, (_, l3, _) in MOVES.items() if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{bad[:5]}")
    audit = []
    for code, (board, l3, why) in MOVES.items():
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
            if cat == SRC:
                moved = True
                continue
            slots.append([cat, cons])
        if not moved:
            print(f"  ⏭ {code} {rec.get('name')} 不在{SRC}，跳过")
            continue
        l2 = l3.split("-")[0]
        hit = [s for s in slots if s[0] == board]
        if hit:
            for x in (l2, l3):
                if x not in hit[0][1]:
                    hit[0][1].append(x)
        elif first == SRC:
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
        new[MARK] = {"at": now, "from": SRC, "to": f"{board}/{l3}", "why": why}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}", "why": why})
    for code, (l3, why) in RETAG.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            continue
        for i in range(1, 10):
            if rec.get(f"category{i}") != SRC:
                continue
            rec[f"concept{i}"] = f"{l3.split('-')[0]}|{l3}"
            d = dict(rec.get("concept_desc") or {})
            d.setdefault(l3.split("-")[0], descs.get(l3.split("-")[0], ""))
            d[l3] = descs.get(l3, d.get(l3, ""))
            rec["concept_desc"] = d
            rs = dict(rec.get("concept_reason") or {})
            rs[f"{l3.split('-')[0]}|{l3}"] = f"{why}（2026-12-06 修正三级）"
            rec["concept_reason"] = rs
            rec[MARK] = {"at": now, "to": f"{SRC}/{l3}", "why": why}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"),
                          "to": f"{SRC}/{l3}", "why": why})
            break
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_power_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "power_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
