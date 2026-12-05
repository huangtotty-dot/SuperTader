# -*- coding: utf-8 -*-
"""量子科技一级板块打标（2026-12-05，owner：需要增加一个量子科技的板块）。

结论：**独立一级板块「量子科技」**，下设 5 个二级：
  量子通信与量子网络 / 量子计算 / 量子精密测量 / 抗量子密码 / 量子材料与光器件
理由：量子横跨通信/计算机/半导体/光通信/材料，任何现有一级板块都装不下；
repo 已有跨行业独立主题先例（商业航天 100 / 低空经济 41 / 可控核聚变 37 / 冰雪经济 16）。

只增不改（铁律）：新槽一律追加在最后一个非空槽之后，不动任何既有 category{i}/concept{i}；
无槽位的票（国盾量子、国仪、普源、腾景等）写 slot1 —— 它们此前没有主板块，不影响 OSC 既有归属。

名单与证据（17 只，tier 记录在 `quantum_tier` 字段）：
  A 核心（量子是主营或已商业化产品）
    688027 国盾量子   量子通信与量子网络 + 量子计算（主营原文：量子通信/计算/测量产品）
    688828 国仪公司-U 量子精密测量（国仪量子；经营范围：量子精密测量/量子计算设备）
    002935 天奥电子   量子精密测量（时间频率/原子钟规模化业务）
    688489 三未信安   抗量子密码（全系列抗量子产品 2024 发布、2025 金融/通信/能源试点）
    603232 格尔软件   抗量子密码（抗量子产品已在券商与海外 PKI 落地）
    003029 吉大正元   抗量子密码（量子密码与抗量子能力已整合进产品）
  B 产业链实质（量子通信网络/器件/运营/权益）
    000555 神州信息   量子通信网络建设与行业应用（与国盾量子合作）
    600487 亨通光电   量子通信光纤与网络工程
    600522 中天科技   量子保密通信光纤光缆
    601728 中国电信   中电信量子集团/量子密话
    002268 电科网安   中国电科量子保密通信/密码
    600120 浙江东方   参股国盾量子
    688337 普源精电   量子测控/精密测量仪器（东财 F10 量子科技成员）
  C 上游材料与光器件（供货关系明确但非量子专属）
    002222 福晶科技   非线性光学晶体（量子光源/量子光学实验材料）
    688195 腾景科技   精密光学元组件（量子通信光学系统）
    300620 光库科技   铌酸锂调制器/光量子器件
    600330 天通股份   铌酸锂/钽酸锂晶体材料

用法：python stock_hunter/tag_quantum_20261205.py [--apply]
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WL = os.path.join(ROOT, "stock_hunter", "watchlist_concept.json")
BACKUP_DIR = os.path.join(ROOT, "tmp")
CAT = "量子科技"

DESCS = {
    "量子科技": "量子通信、量子计算、量子精密测量与抗量子密码等量子信息技术产业链。",
    "量子通信与量子网络": "QKD 设备、量子保密通信网络、量子加密应用与运营服务。",
    "量子计算": "量子处理器、测控系统、量子计算云与配套设备。",
    "量子精密测量": "原子钟、量子传感、量子测控与高端科学仪器。",
    "抗量子密码": "面向量子计算威胁的后量子/抗量子密码算法、芯片与产品。",
    "量子材料与光器件": "量子通信/计算用光学晶体、光量子器件与调制器材料。",
}

# code: (name, tier, [(sub_concept, reason), ...])
TARGETS = {
    "688027": ("国盾量子", "A", [
        ("量子通信与量子网络", "公司主营量子通信、量子计算、量子精密测量产品（公司资料原文）；在建远距离/高速时间相位 QKD 与城域集控站产能。"),
        ("量子计算", "公司量子计算业务包含超导量子计算整机与测控系统，属主营三大方向之一。"),
    ]),
    "688828": ("国仪公司-U", "A", [
        ("量子精密测量", "国仪量子：经营范围含量子精密测量、量子计算相关设备研发生产销售；主营高端科学仪器与增强型量子传感器。"),
    ]),
    "002935": ("天奥电子", "A", [
        ("量子精密测量", "主营时间频率产品（原子钟、授时守时）与北斗应用，原子钟是量子精密测量的规模化落地。"),
    ]),
    "688489": ("三未信安", "A", [
        ("抗量子密码", "全系列抗量子密码产品 2024 年发布、2025 年在金融/通信/能源完成试点迁移（公司披露）。"),
    ]),
    "603232": ("格尔软件", "A", [
        ("抗量子密码", "抗量子产品已在银河证券、国泰海通及海外 PKI 项目落地（公司披露）。"),
    ]),
    "003029": ("吉大正元", "A", [
        ("抗量子密码", "将传统密码、量子密码与抗量子密码能力整合进 PKI/身份认证产品（公司披露）。"),
    ]),
    "000555": ("神州信息", "B", [
        ("量子通信与量子网络", "与国盾量子合作，承担量子通信网络建设与行业应用集成（公开合作与项目）。"),
    ]),
    "600487": ("亨通光电", "B", [
        ("量子通信与量子网络", "量子通信光纤与网络工程供应商（东财 F10 量子科技成员；通信网络主业）。"),
    ]),
    "600522": ("中天科技", "B", [
        ("量子通信与量子网络", "光纤光缆用于量子保密通信网络（东财 F10 量子科技成员；通信主业）。"),
    ]),
    "601728": ("中国电信", "B", [
        ("量子通信与量子网络", "旗下中电信量子集团，运营量子密话/量子加密通信业务（公开业务）。"),
    ]),
    "002268": ("电科网安", "B", [
        ("量子通信与量子网络", "中国电科体系信息安全企业，布局量子保密通信与密码（东财 F10 量子科技成员）。"),
    ]),
    "600120": ("浙江东方", "B", [
        ("量子通信与量子网络", "参股国盾量子，间接持有量子通信龙头权益（公司公告）。"),
    ]),
    "688337": ("普源精电", "B", [
        ("量子精密测量", "通用电子测量仪器厂商，具备量子测控/波形发生等仪器能力（东财 F10 量子科技成员）。"),
    ]),
    "002222": ("福晶科技", "C", [
        ("量子材料与光器件", "非线性光学晶体（BBO/LBO 等）是量子光源与量子光学实验的核心材料（公司主业）。"),
    ]),
    "688195": ("腾景科技", "C", [
        ("量子材料与光器件", "精密光学元组件供应量子通信/量子光学系统（东财 F10 量子科技成员；光学主业）。"),
    ]),
    "300620": ("光库科技", "C", [
        ("量子材料与光器件", "铌酸锂调制器等光器件用于量子通信系统（东财 F10 量子科技成员；光器件主业）。"),
    ]),
    "600330": ("天通股份", "C", [
        ("量子材料与光器件", "铌酸锂/钽酸锂晶体材料，用于光调制与量子光子学器件（电子材料业务）。"),
    ]),
}


def next_slot(r):
    used = [i for i in range(1, 10) if str(r.get(f"category{i}", "") or "").strip()]
    return (max(used) + 1) if used else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.load(open(WL, encoding="utf-8"))
    changed = []
    for code, (name, tier, pairs) in TARGETS.items():
        r = data.get(code)
        if not isinstance(r, dict):
            print("跳过（不在 watchlist）", code, name)
            continue
        if r.get("name") != name:
            print("名称不符，跳过", code, name, "实际", r.get("name"))
            continue
        slots = [str(r.get(f"category{i}", "") or "") for i in range(1, 10)]
        if CAT in slots:
            print("已打标，跳过", code, name)
            continue
        i = next_slot(r)
        # 无编号槽但存在 legacy category：先下沉到 slot1，避免量子槽顶掉主板块
        if i == 1 and str(r.get("category", "") or "").strip():
            legacy_cat = str(r.get("category")).split("|")[0].strip()
            legacy_con = str(r.get("concept", "") or "").split("|")[0].strip()
            if legacy_cat:
                r["category1"], r["concept1"] = legacy_cat, legacy_con
                i = 2
        for sub, reason in pairs:
            if i > 9:
                raise SystemExit(f"{code} 槽位超限")
            r[f"category{i}"] = CAT
            r[f"concept{i}"] = sub
            r.setdefault("concept_reason", {})[sub] = f"{name}：{reason}"
            i += 1
        r.setdefault("concept_desc", {})
        for sub, _ in pairs:
            r["concept_desc"].setdefault(sub, DESCS[sub])
        r["concept_desc"].setdefault(CAT, DESCS[CAT])
        r["quantum_tier"] = tier
        r["quantum_tagged_at"] = "2026-12-05"
        r["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        changed.append((code, name, tier, [s for s, _ in pairs]))
        print("将添加", code, name, tier, [s for s, _ in pairs])
    print("合计", len(changed), "只")
    if not args.apply:
        print("（dry-run，未写盘）")
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    bak = os.path.join(BACKUP_DIR, time.strftime("quantum_backup_%Y%m%d_%H%M%S.json"))
    shutil.copy2(WL, bak)
    with open(WL, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("已写盘；备份", bak)


if __name__ == "__main__":
    main()
