# -*- coding: utf-8 -*-
"""半导体「功率半导体」× 「芯片设计-模拟与电源管理」重复收口（2026-12-06）。

背景：owner「半导体中『功率半导体』与芯片设计中的『模拟与电源管理』感觉有点重复 请优化」。

原因：两条口径交叉——`功率半导体` 的定义是「功率分立器件、功率模块**及其芯片设计业务**」，
`芯片设计-模拟与电源管理` 又按「模拟信号链、电源管理、驱动和电源芯片设计」收人 ⇒
同时做器件与电源 IC 的公司会被挂两条，在半导体面板里同一只票出现两次。
11-29 审计后共 7 只双挂：300671 富满微、600171 上海贝岭、688172 燕东微、
688230 芯导科技、688380 中微半导、688508 芯朋微、688693 锴威特。

收口规则（沿用审计理由里那句「相关度按上市公司主业边界判定」）：
  按**公司自述主营**只保留一个「产品口径」；两条都写进主营的（模拟＋功率并列）才保留双挂。

逐只核实结论（iFinD 公司资料 + 2025 年报）：
  · 688508 芯朋微  主营「电源管理集成电路的研发和销售」；2025 年报收入按应用拆分
                   （家电芯片 66.3%/工控功率芯片 18.4%/标准电源芯片 15.0%），功率器件
                   无独立收入且公司口径为"新品类、器件收入下滑" ⇒ 撤「功率半导体」。
  · 688693 锴威特  自述「功率半导体的设计、研发和销售」；功率器件 43.3% ＋ 功率 IC 53.1%，
                   功率 IC（PWM/驱动/DC-DC）属功率半导体的"芯片设计业务" ⇒ 撤「模拟与电源管理」。
  · 688230 芯导科技 自述「功率半导体的研发与销售」，产品以 TVS/MOSFET/SBD/GaN/IGBT/SiC 器件
                   为主、电源 IC 为配套 ⇒ 撤「模拟与电源管理」。
  · 300671 富满微  MOSFET 类（功率器件）收入 1.204 亿、占比 14.12%（2025 年报单列，2026H1 10.12%）
                   ⇒ 达到 10% 口径，**两条都保留**（电源管理 36.3%＋LED 驱动 33.6% 也是独立披露）。
  · 688380 中微半导 自述「集成电路…芯片的研发、设计与销售」，MCU/ASIC/SoC 为主营，
                   功率器件为附带产品 ⇒ 撤「功率半导体」。
  · 600171 上海贝岭 自述「模拟及功率芯片的设计及开发」，2025 年电源管理 26.0%＋信号链 24.8%
                   ＋功率器件 14.2% ⇒ 两条都保留（并列主营）。
  · 688172 燕东微  自述「分立器件及模拟集成电路、高稳定集成电路及器件的设计、生产及销售」，
                   产品解决方案（分立器件＋模拟 IC）45.9%＋制造服务 44.3% ⇒ 两条都保留。

用法：
    python stock_hunter/converge_power_labels_20261206.py            # dry-run
    python stock_hunter/converge_power_labels_20261206.py --apply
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
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"

POWER = "功率半导体-功率器件与模块"
ANALOG = "芯片设计-模拟与电源管理"
MARK = "power_label_converge_20261206"

# code -> (要保留的标签, 要撤的标签, 撤标签的理由)
TARGETS = {
    "688508": (ANALOG, POWER,
               "主营为电源管理集成电路设计；2025 年报收入按应用披露（家电 66.3%/工控功率 18.4%/"
               "标准电源 15.0%），功率器件/模块为公司口径的‘新品类’且无独立收入，不达主业边界。"),
    "688380": (ANALOG, POWER,
               "自述主营为集成电路芯片研发设计，MCU/ASIC/SoC 为主营；功率器件为附带产品、"
               "无收入单列，不达主业边界。"),
    "688693": (POWER, ANALOG,
               "自述主营为功率半导体的设计研发销售；功率器件 43.3%＋功率 IC 53.1%，"
               "功率 IC（PWM/驱动/DC-DC）属功率半导体的芯片设计业务口径，不另挂模拟 IC。"),
    "688230": (POWER, ANALOG,
               "自述主营为功率半导体的研发与销售；2025 年功率器件收入 91.59%（TVS 56.3%/MOSFET 22.6%），"
               "功率 IC（负载开关/充电/过压/DC-DC）仅 8.41%，不达 10% 口径，不另挂模拟 IC。"),
}


def _split(slot):
    return [x for x in str(slot or "").split("|") if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    audit = []

    for code, (keep, drop, reason) in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise SystemExit(f"缺少记录 {code}")
        before = []
        for i in range(1, 10):
            before += _split(rec.get(f"concept{i}"))
        if drop not in before:
            print(f"  ⏭  {code} {rec.get('name')} 已无 {drop}，跳过")
            continue
        if keep not in before:
            raise SystemExit(f"{code} 连 {keep} 都没有，拒绝处理")
        # 逐槽位重建：把 drop 从各槽移除，空槽删除并把后续槽前移
        slots = []
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat:
                continue
            cons = [c for c in _split(rec.get(f"concept{i}")) if c != drop]
            slots.append((cat, cons))
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        n = 1
        for cat, cons in slots:
            if not cons:
                continue
            new[f"category{n}"] = cat
            new[f"concept{n}"] = "|".join(cons)
            n += 1
        # 单值镜像字段
        if "category" in rec and "concept" in rec:
            new["category"] = new.get("category1", rec.get("category"))
            new["concept"] = new.get("concept1", rec.get("concept"))
        # 理由/描述：撤掉的概念条目删除，保留的补上收口语义
        for field in ("concept_reason", "concept_desc"):
            d = dict(new.get(field) or {})
            d.pop(drop, None)
            new[field] = d
        new.setdefault("concept_reason", {})[keep] = (
            (new["concept_reason"].get(keep) or "").split("　【2026-12-06 收口】")[0].rstrip("。") + "。"
            f"　【2026-12-06 收口】与功率半导体口径去重：{reason}")
        new[MARK] = {"at": now, "kept": keep, "dropped": drop, "reason": reason}
        new["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"),
                      "before": before, "after": [x for _, cs in slots for x in cs],
                      "kept": keep, "dropped": drop, "reason": reason})
        data[code] = new
        print(f"  ✔ {code} {rec.get('name')}: 撤 {drop}，保留 {keep}")

    if not audit:
        print("无变化")
        return
    print(f"共 {len(audit)} 只；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return

    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_power_converge_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    audit_fp = OUT_DIR / f"power_label_converge_20261206.json"
    audit_fp.write_text(json.dumps(
        {"at": now, "mark": MARK, "rule": "按公司自述主营只保留一个产品口径；并列主营才双挂",
         "changes": audit, "backup": str(bak)}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {audit_fp}")


if __name__ == "__main__":
    main()
