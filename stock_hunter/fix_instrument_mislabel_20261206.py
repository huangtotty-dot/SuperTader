# -*- coding: utf-8 -*-
"""仪器仪表批量误挂「机器人-传感器」迁出（2026-12-06）。

背景：2026-12-05 的 `unclassified_fill` 批量填充把 legacy 行业「仪器仪表制造业」的
34 只票按关键词映射进了 `机器人 / 电机电控与感知-传感器`，理由都是一句
「XX：传感器。」。其中 `电机电控与感知-传感器` 的定义是**力/力矩、六维力、触觉传感器**
（机器人专用），与这些公司的实际业务（燃气表/水表/电表/分析/检测/测量仪器）无关。

本脚本把 33 只（先锋电子已单票修正）按业务迁到对应板块：
  · 燃气表 → 环保与公用 / 燃气与供热-燃气
  · 水表/智慧水务 → 环保与公用 / 环保与水务-水务与公用
  · 电表/用电采集 → 电力 / 电网设备-智能电表与采集
  · 分析/检测/测量/称重/监测仪器 → 通用机械 / 基础件与工具-精密件与仪器

用法：
    python stock_hunter/fix_instrument_mislabel_20261206.py            # dry-run
    python stock_hunter/fix_instrument_mislabel_20261206.py --apply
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

MARK = "instrument_mislabel_fix_20261206"
DROP_CAT = "机器人"
DROP_KEY_PREFIX = "电机电控与感知"

GAS = ("环保与公用", "燃气与供热", "燃气与供热-燃气")
WATER = ("环保与公用", "环保与水务", "环保与水务-水务与公用")
METER = ("电力", "电网设备", "电网设备-智能电表与采集")
INST = ("通用机械", "基础件与工具", "基础件与工具-精密件与仪器")

# code -> (目标三元组, 业务说明)
TARGETS = {
    # 燃气表
    "002849": (GAS, "智能燃气表（民用/工商业）与智慧燃气系统"),
    "688528": (GAS, "物联网智能燃气表与燃气安全监测终端"),
    "301303": (GAS, "燃气计量仪表（膜式/超声波燃气表、流量计）"),
    # 水表 / 智慧水务
    "603700": (WATER, "机械与智能水表龙头，供水计量终端"),
    "300897": (WATER, "智慧水务：智能水表与供水管网监测系统"),
    "300371": (WATER, "超声水表与超声热量表"),
    "300259": (WATER, "智能水表/燃气表/热量表及物联网抄表系统（以水务为主）"),
    # 电表 / 用电信息采集
    "002546": (METER, "用电信息采集终端与智能电表"),
    "920029": (METER, "智能电能表与用电信息采集（含海外 AMI）"),
    # 仪器仪表
    "300112": (INST, "工业自动化仪表：执行器、阀门与流量仪表"),
    "300306": (INST, "光电检测与测量仪器"),
    "300341": (INST, "显微镜与电气检测仪器"),
    "300417": (INST, "机动车检测仪器"),
    "300466": (INST, "称重计量与工业检测装备"),
    "300515": (INST, "煤质分析仪器"),
    "300572": (INST, "机动车检测系统与检测仪器"),
    "300667": (INST, "MEMS 工业传感器与无线传感网"),
    "300800": (INST, "环境监测仪器与环境监测系统"),
    "301129": (INST, "智慧供热：热量表、供热计量与调控设备"),
    "603100": (INST, "工业自动化仪表龙头（压力/温度/流量/执行器）"),
    "688112": (INST, "示波器、信号源等通用电子测量仪器"),
    "688115": (INST, "定制化工业自动化检测模块"),
    "688283": (INST, "无线电测试仿真仪器"),
    "688583": (INST, "三维视觉测量（3D 扫描仪）"),
    "688600": (INST, "分析检测仪器（气相/液相色谱等）"),
    "688628": (INST, "电子测量仪表（万用表/示波器/钳形表）"),
    "688671": (INST, "环境监测物联网仪器与平台"),
    "688768": (INST, "工业设备状态监测与故障诊断（传感器+平台）"),
    "920476": (INST, "分析仪器（凯氏定氮、微波消解等）"),
    "920651": (INST, "供热计量与温控产品（超声波热量表）"),
    "920685": (INST, "生物实验仪器（超声破碎、冻干机等）"),
    "920879": (INST, "工程安全监测传感器与数据采集"),
    "920961": (INST, "无线通信测试仪器"),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    audit = []
    for code, (target, biz) in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}，跳过")
            continue
        cats = [rec.get(f"category{i}") for i in range(1, 10) if rec.get(f"category{i}")]
        if DROP_CAT not in cats:
            print(f"  ⏭ {code} {rec['name']} 已不在机器人，跳过")
            continue
        board, l2, l3 = target
        slot = f"{l2}|{l3}"
        # 保留非机器人的其它槽位
        slots = []
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat or cat == DROP_CAT:
                continue
            slots.append((cat, str(rec.get(f"concept{i}") or "")))
        if not any(c == board for c, _ in slots):
            slots.append((board, slot))
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        for n, (cat, cons) in enumerate(slots, 1):
            new[f"category{n}"] = cat
            new[f"concept{n}"] = cons
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")
        d = {k: v for k, v in (new.get("concept_desc") or {}).items()
             if DROP_KEY_PREFIX not in k}
        d.setdefault(l2, descs.get(l2, ""))
        d.setdefault(l3, descs.get(l3, ""))
        new["concept_desc"] = d
        rs = {k: v for k, v in (new.get("concept_reason") or {}).items()
              if DROP_KEY_PREFIX not in k}
        rs[slot] = (f"{rec['name']}（{code}）：{biz}。"
                    "原「机器人/电机电控与感知-传感器」为 2026-12-05 按 legacy 行业"
                    "「仪器仪表制造业」关键词自动填充，与机器人传感（力/力矩、六维力、触觉）"
                    "无关，2026-12-06 按主业迁出。")
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": "机器人/电机电控与感知-传感器",
                     "to": f"{board}/{slot}", "biz": biz}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec["name"], "to": f"{board}/{slot}", "biz": biz})
        print(f"  ✔ {code} {rec['name']}: 机器人 → {board}/{l3}（{biz}）")

    print(f"共 {len(audit)} 只；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply or not audit:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_instrument_fix_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "instrument_mislabel_fix_20261206.json"
    fp.write_text(json.dumps({"at": now, "rule": "按主业迁出「机器人-传感器」",
                              "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
