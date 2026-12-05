# -*- coding: utf-8 -*-
"""量子科技板块 · 12-04 涨停名单补充（2026-12-05 第二轮）。

依据 2026-12-04 涨停榜「涨停原因」里带量子的票，逐只核证据：
  已有：688489 三未信安 / 002268 电科网安 / 603232 格尔软件 / 000555 神州信息 / 600120 浙江东方
  本轮补（东财量子科技成员，主营可解释量子关联）：
    688709 成都华微  量子计算（特种 IC/ADC/FPGA 是量子测控链路的上游器件；F10 所属板块含量子科技）
    600198 大唐电信  抗量子密码（安全芯片主业；12-04 涨停原因「抗量子芯片」；东财量子科技板块成员）
    600571 信雅达    抗量子密码（金融科技/商用密码；F10 所属板块含量子科技）
  本轮不补（12-04 只出现在涨停原因里，主营无量子、东财 F10 与板块均未收录）：
    688081 兴图新科（军工视频指挥）、000521 长虹美菱（家电）、603038 华立股份（家居建材/智慧水务）

只增不改：槽位追加在既有槽之后。
用法：python stock_hunter/tag_quantum_add_20261205.py [--apply]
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
    "量子计算": "量子处理器、测控系统、量子计算云与配套设备。",
    "抗量子密码": "面向量子计算威胁的后量子/抗量子密码算法、芯片与产品。",
}

TARGETS = {
    "688709": ("成都华微", [("量子计算", "特种集成电路（FPGA/ADC/接口）是量子测控链路的上游器件；东财 F10「所属板块」含量子科技，12-04 涨停原因「量子科技+特种集成电路」。")]),
    "600198": ("大唐电信", [("抗量子密码", "安全芯片主业，12-04 涨停原因「抗量子芯片+安全芯片」；东财量子科技板块成员。")]),
    "600571": ("信雅达", [("抗量子密码", "金融科技+商用密码业务；东财 F10「所属板块」含量子科技，12-04 涨停原因「量子安全」。")]),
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
    for code, (name, pairs) in TARGETS.items():
        r = data.get(code)
        if not isinstance(r, dict) or r.get("name") != name:
            print("跳过（缺失/名称不符）", code, name)
            continue
        if CAT in [str(r.get(f"category{i}", "") or "") for i in range(1, 10)]:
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
            r[f"category{i}"] = CAT
            r[f"concept{i}"] = sub
            r.setdefault("concept_reason", {})[sub] = f"{name}：{reason}"
            i += 1
        r.setdefault("concept_desc", {})
        for sub, _ in pairs:
            r["concept_desc"].setdefault(sub, DESCS[sub])
        r["concept_desc"].setdefault(CAT, DESCS[CAT])
        r["quantum_tier"] = "C"
        r["quantum_tagged_at"] = "2026-12-05"
        r["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        changed.append((code, name, [s for s, _ in pairs]))
        print("将添加", code, name, [s for s, _ in pairs])
    print("合计", len(changed), "只")
    if not args.apply:
        print("（dry-run，未写盘）")
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    bak = os.path.join(BACKUP_DIR, time.strftime("quantum_add_backup_%Y%m%d_%H%M%S.json"))
    shutil.copy2(WL, bak)
    with open(WL, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("已写盘；备份", bak)


if __name__ == "__main__":
    main()
