# -*- coding: utf-8 -*-
"""工业母机拆分 · 第二批（其它一级板块误分类排查，2026-12-28）。

排查范围：除「工业母机」外的全部一级板块，按 主营/产品 + 东财行业链 + 工业母机/机床工具标签
逐只复核。只迁移主营就是机床/刀具/数控装备的公司，跨行业自动化集成/PCB专用设备/光伏电池设备/
锂电设备/轴承/磨具材料等仍保留原板块。

本批迁移 5 只：
  · 920870 恒进感应（通用机械 → 工业母机）：感应热处理装备/机床工具（东财机床工具）。
  · 920238 长鹰硬科（通用机械 → 工业母机）：硬质合金刀具（东财工业母机/工具）。
  · 300946 恒而达（通用机械 → 工业母机）：智能数控装备/金属切削工具（锯切/模切装备）。
  · 002943 宇晶股份（光伏 → 工业母机，保留光伏副槽）：高精密切/磨/抛数控设备。
  · 603011 合锻智能（可控核聚变 → 工业母机，保留可控核聚变副槽）：液压机/机械压力机成形机床。

用法：python stock_hunter/split_industrial_machine_tool_phase2_20261228.py [--apply]
"""
import argparse, json, shutil, sys, time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
DESC_FP = ROOT / "config" / "concept_desc.json"
OV_FP = ROOT / "config" / "board_overrides.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
TARGET = "工业母机"
CONCEPT = "智能装备与机床|智能装备与机床-机床"
MARK = "industrial_machine_tool_phase2_20261228"

# code: (name, source_board, tier, keep_source_as_secondary, reason)
TARGETS = {
    "920870": ("恒进感应", "通用机械", "A", False,
               "感应热处理装备/机床工具，东财行业机床工具+工业母机。"),
    "920238": ("长鹰硬科", "通用机械", "B", False,
               "硬质合金刀具，东财行业工业母机/工具，原通用机械仅历史兜底。"),
    "300946": ("恒而达", "通用机械", "B", False,
               "智能数控装备及其核心工作/功能部件（金属切削工具/锯切模切数控装备）。"),
    "002943": ("宇晶股份", "光伏", "A", True,
               "高精密切、磨、抛数控设备研发生产；保留光伏设备副槽。"),
    "603011": ("合锻智能", "可控核聚变", "A", True,
               "液压机/机械压力机成形机床为核聚变延伸件的主业；保留可控核聚变副槽。"),
}


def _slots(rec):
    return [(str(rec.get(f"category{i}", "") or "").strip(),
             str(rec.get(f"concept{i}", "") or "").strip())
            for i in range(1, 10) if str(rec.get(f"category{i}", "") or "").strip()]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    ov = json.loads(OV_FP.read_text(encoding="utf-8")) if OV_FP.exists() else {}
    errors = []
    for code, (name, src, tier, keep_src, reason) in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            errors.append(f"不在 watchlist {code} {name}"); continue
        if rec.get("name") != name:
            errors.append(f"名称不符 {code}: {name} vs {rec.get('name')}")
        slots = _slots(rec)
        if not any(cat == src for cat, _ in slots):
            errors.append(f"源板块不含 {src}: {code} {name} slots={slots}")
    if errors:
        raise SystemExit("校验失败：\n" + "\n".join(errors))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    changes = []
    for code, (name, src, tier, keep_src, reason) in sorted(TARGETS.items()):
        rec = data[code]
        before = _slots(rec)
        rest = [(c, con) for c, con in before if c != src]
        if keep_src:
            src_slot = next((x for x in before if x[0] == src), None)
            if src_slot:
                rest = [src_slot] + rest
        new_slots = [(TARGET, CONCEPT)] + rest
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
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
        new[MARK] = {"at": now, "from": src, "to": TARGET, "before_slots": [list(x) for x in before]}
        new["updated_at"] = now
        data[code] = new
        changes.append({"code": code, "name": name, "source": src, "tier": tier,
                        "keep_source_secondary": keep_src,
                        "before": [list(x) for x in before], "after": [list(x) for x in new_slots],
                        "reason": reason})
        print(f"迁移 {code} {name} {src}->{TARGET} keep_src={keep_src} {before} -> {new_slots}")
    if not args.apply:
        print(f"合计 {len(changes)} 只；dry-run 未写盘"); return
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / time.strftime("watchlist_before_industrial_machine_tool_phase2_%Y%m%d_%H%M%S.json")
    shutil.copy2(WL, bak)
    WL.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    mp = ov.get("map") if isinstance(ov, dict) else None
    updated = 0
    if isinstance(mp, dict):
        for code in TARGETS:
            if code in mp:
                mp[code] = TARGET; updated += 1
        ov["generated_at"] = now
        OV_FP.write_text(json.dumps(ov, ensure_ascii=False, indent=1), encoding="utf-8")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    audit = {"at": now, "owner": "其它板块→工业母机 第二批误分类排查", "n_moved": len(changes),
             "moved": changes, "backup": str(bak), "overrides_updated": updated}
    (OUT_DIR / "industrial_machine_tool_split_phase2_20261228.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写盘 {len(changes)} 只；备份 {bak}；兜底映射更新 {updated} 条")


if __name__ == "__main__":
    main()
