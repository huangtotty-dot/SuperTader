# -*- coding: utf-8 -*-
"""先锋电子（002767）板块归位（2026-12-06）。

背景：owner「帮我查下先锋电子 看看它属于哪些板块 然后补充到对应选股猎手中」。

查证（2025 年年度报告，2026-04 披露）：
  · 杭州先锋电子技术，城市燃气行业智能计量与安全解决方案商（35 年）；
  · 收入 7.11 亿元（+14.64%），归母净利 0.278 亿元（+4.96%）；
  · 产品结构：无线远传智能燃气表（含 NB-IoT 物联网表）5.88 亿元、占 82.65%；
    工商业智能燃气表 0.73 亿元；另有燃气安全监测平台 / 智慧燃气驾驶舱等系统。

改前标签：`机器人 / 电机电控与感知|电机电控与感知-传感器`
  —— 来自 2026-12-05 的 `unclassified_fill` 批量填充（理由只有「先锋电子：传感器。」），
  按 legacy 行业「仪器仪表制造业」关键词映射，与机器人产业无关（同类误挂 34 只，另案处理）。

本次改动（单票）：
  1. 移除 `机器人 / 电机电控与感知|电机电控与感知-传感器`（关键词误挂）；
  2. 新增 `环保与公用 / 燃气与供热|燃气与供热-燃气`——城市燃气产业链的计量终端与
     安全监测设备（下游客户即城市燃气公司），与既有「燃气」三级同组；
  3. 记录 concept_desc / concept_reason / 标记 `gas_meter_board_fix_20261206`。

用法：
    python stock_hunter/tag_gas_meter_002767_20261206.py            # dry-run
    python stock_hunter/tag_gas_meter_002767_20261206.py --apply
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

CODE = "002767"
MARK = "gas_meter_board_fix_20261206"
BOARD = "环保与公用"
L2 = "燃气与供热"
L3 = "燃气与供热-燃气"
SLOT = f"{L2}|{L3}"
DROP_CAT = "机器人"
DROP_SLOT = "电机电控与感知|电机电控与感知-传感器"

REASON = ("先锋电子（002767）：城市燃气行业智能计量与安全解决方案商。2025 年营业收入 7.11 亿元，"
          "其中无线远传智能燃气表（含 NB-IoT/NB-IoT 物联网表）5.88 亿元、占 82.65%，"
          "工商业智能燃气表 0.73 亿元，另有燃气安全监测平台与智慧燃气系统；"
          "下游客户为城市燃气公司 ⇒ 归入燃气产业链的计量终端与安全设备。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    rec = data.get(CODE)
    if not isinstance(rec, dict):
        raise SystemExit(f"缺少记录 {CODE}")
    before = [rec.get(f"{k}{i}") for i in range(1, 10)
              for k in ("category", "concept") if rec.get(f"{k}{i}")]
    print("改前：", [(rec.get(f"category{i}"), rec.get(f"concept{i}"))
                    for i in range(1, 10) if rec.get(f"category{i}")])

    slots = []
    for i in range(1, 10):
        cat = rec.get(f"category{i}")
        if not cat:
            continue
        if cat == DROP_CAT:
            cons = [c for c in str(rec.get(f"concept{i}") or "").split("|")
                    if c and "电机电控与感知" not in c]
            print(f"  撤 {cat} / {rec.get(f'concept{i}')}")
            if not cons:
                continue
            slots.append((cat, cons))
        else:
            slots.append((cat, [c for c in str(rec.get(f"concept{i}") or "").split("|") if c]))
    if not any(cat == BOARD for cat, _ in slots):
        slots.append((BOARD, [SLOT]))   # SLOT 本身就是「L2|L3」
        print(f"  加 {BOARD} / {SLOT}")
    else:
        print("  已含环保与公用，跳过新增")

    new = {k: v for k, v in rec.items()
           if not (k.startswith("category") and k[8:].isdigit())
           and not (k.startswith("concept") and k[7:].isdigit())}
    for n, (cat, cons) in enumerate(slots, 1):
        new[f"category{n}"] = cat
        new[f"concept{n}"] = "|".join(cons)
    new["category"] = new.get("category1", "")
    new["concept"] = new.get("concept1", "")
    d = dict(new.get("concept_desc") or {})
    d[L2] = descs.get(L2) or d.get(L2, "")
    d[L3] = descs.get(L3) or d.get(L3, "")
    d.pop("电机电控与感知", None) if not any("电机电控与感知" in c for _, cs in slots for c in cs) else None
    if not any("电机电控与感知" in c for _, cs in slots for c in cs):
        for k in ("电机电控与感知", "电机电控与感知-传感器"):
            d.pop(k, None)
    new["concept_desc"] = d
    rs = dict(new.get("concept_reason") or {})
    for k in ("电机电控与感知|电机电控与感知-传感器",):
        rs.pop(k, None)
    rs[SLOT] = REASON
    new["concept_reason"] = rs
    new[MARK] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "dropped": f"{DROP_CAT}/{DROP_SLOT}", "added": f"{BOARD}/{SLOT}",
                 "evidence": "2025 年年度报告：无线远传智能燃气表 82.65%、工商业燃气表 10.2%"}
    new["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data[CODE] = new
    print("改后：", [(new.get(f"category{i}"), new.get(f"concept{i}"))
                    for i in range(1, 10) if new.get(f"category{i}")])

    if not args.apply:
        print("dry-run（加 --apply 写入）")
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_gas_meter_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    audit = OUT_DIR / f"gas_meter_board_fix_20261206.json"
    audit.write_text(json.dumps({"code": CODE, "before": before, "reason": REASON,
                                 "backup": str(bak)}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {audit}")


if __name__ == "__main__":
    main()
