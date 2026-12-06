# -*- coding: utf-8 -*-
"""有色金属：2026-12-05 自动填充的同类错挂纠正（2026-12-06）。

背景：owner「继续查下 看看有没有和中州特材同样的情况」。中洲特材（300963）被 legacy 行业名
「有色金属冶炼和压延加工业」关键词映射到「工业金属-铝」，实际是镍钴基高温耐蚀合金。
全表 111 只有色金属记录都是这一批 `unclassified_fill_20261205`，逐只核对后确认同型错挂 14 只：

  → 工业金属-铅锌：罗平锌电（锌）、金徽股份（铅锌矿）
  → 工业金属-铜  ：海亮股份（铜管/铜箔为主）、电工合金（铜合金接触线）
  → 稀有金属-钛锆铌镁：金天钛业（钛合金）、安宁股份（钒钛磁铁矿）、天工股份（钛及钛合金）
  → 稀有金属-稀土：盛和资源（稀土矿采选/冶炼分离）
  → 其他材料与配套-金属新材料：合金投资（镍基合金）、富邦新材（银基电接触材料，已剥离铝型材）、
                               有研复材（金属基/硅铝复合材料）
  → 稀有金属-钴镍（**新建三级**）：寒锐钴业、腾远钴业、力勤资源

新建三级 `稀有金属-钴镍`（钴/镍没有既有三级，硬塞钛锆铌镁或铝都不对）：脚本幂等写入
`config/concept_desc.json`。

未改（留待 owner 定）：
  · 中国铀业（001280，铀矿采选）——现挂「工业金属-铜」，有色金属三级里没有铀的座；
    是否新建「稀有金属-铀与核燃料」需拍板。
  · 江钨装备（600397，现主营磁选装备，钨/钽铌资产在定增注入中）——现挂「稀有金属-钨」，
    属前瞻性挂靠，按"只按已核实主业"应再议。
  · 宜安科技（300328，镁合金/液态金属，现挂「稀有金属-钨」）——业务口径未查到确证材料，
    本次不动，待核实后归「金属新材料」。
  · 钢铁与制品（68 只）里混入大量「金属制品业」（哈尔斯/奥瑞金/坚朗五金/王力安防/艾芬达…）
    与矿采选/炭素，同一批关键词映射的产物，需新设「金属制品」三级后另案迁移。

用法：
    python stock_hunter/fix_nonferrous_autofill_20261206.py            # dry-run
    python stock_hunter/fix_nonferrous_autofill_20261206.py --apply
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
MARK = "nonferrous_autofill_fix_20261206"
BOARD = "有色金属"
NEW_L3 = "稀有金属-钴镍"
NEW_L3_DESC = "钴、镍等能源金属的冶炼、加工与回收（含红土镍矿、钴盐与前驱体原料）。"

GOLD = "其他材料与配套-金属新材料"
COBALT = NEW_L3
TARGETS = {
    # 铅锌
    "002114": ("工业金属-铅锌", "罗平锌电：锌冶炼及压延（锌锭、锌合金），非铝。"),
    "603132": ("工业金属-铅锌", "金徽股份：铅锌矿采选与冶炼，非铜。"),
    # 铜
    "002203": ("工业金属-铜", "海亮股份：铜管、铜棒、铜箔为主业（铝管为配套产品）。"),
    "300697": ("工业金属-铜", "电工合金：铜合金接触线/绞线，非铝。"),
    # 钛
    "688750": ("稀有金属-钛锆铌镁", "金天钛业：钛及钛合金材料，非铝。"),
    "002978": ("稀有金属-钛锆铌镁", "安宁股份：钒钛磁铁矿采选（钛精矿/钒钛），非铜。"),
    "920068": ("稀有金属-钛锆铌镁", "天工股份：钛及钛合金线材/板材/管材（2025 年钛产品占收入 94.45%）。"),
    # 稀土
    "600392": ("稀有金属-稀土", "盛和资源：稀土矿采选、冶炼分离与金属加工，非钨主业。"),
    # 金属新材料
    "000633": (GOLD, "合金投资：镍基合金材料（Inconel/Monel 等电真空与耐蚀合金），非铝。"),
    "600768": (GOLD, "富邦新材：银基电接触材料（2025 年占收入 70%），铝型材业务已剥离、仅余铝铸棒贸易。"),
    "688811": (GOLD, "有研复材：金属基复合材料（硅铝/铝基复材、双金属层状）与特种有色金属合金。"),
    # 钴镍
    "300618": (COBALT, "寒锐钴业：钴粉、钴盐与铜钴资源，非铝。"),
    "301219": (COBALT, "腾远钴业：钴、铜、镍及电池材料前驱体，非钛锆铌镁。"),
    "001246": (COBALT, "力勤资源：红土镍矿湿法冶炼（镍钴产品），非钛锆铌镁。"),
}


def _split(slot):
    return [x for x in str(slot or "").split("|") if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    audit = []

    for code, (new_l3, reason) in TARGETS.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        slots = [(rec.get(f"category{i}"), _split(rec.get(f"concept{i}")))
                 for i in range(1, 10) if rec.get(f"category{i}")]
        if not any(cat == BOARD for cat, _ in slots):
            print(f"  ⏭ {code} {rec.get('name')} 不在有色金属，跳过")
            continue
        new_l2 = new_l3.split("-")[0]
        done = False
        new_slots = []
        for cat, cons in slots:
            if cat != BOARD:
                new_slots.append((cat, cons))
                continue
            # 只替换有色金属槽：保留不冲突的其它段（如「成分股」等不会出现在这里）
            keep = [c for c in cons if c.split("-")[0] not in
                    ("工业金属", "贵金属", "稀有金属", "其他材料与配套")]
            for c in (new_l2, new_l3):
                if c not in keep:
                    keep.append(c)
            new_slots.append((cat, keep))
            done = True
        if not done:
            continue
        before = [f"{cat}/{ '|'.join(cons)}" for cat, cons in slots if cat == BOARD]
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        for n, (cat, cons) in enumerate(new_slots, 1):
            new[f"category{n}"] = cat
            new[f"concept{n}"] = "|".join(cons)
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")
        d = {k: v for k, v in (new.get("concept_desc") or {}).items()
             if k.split("-")[0] not in ("工业金属", "稀有金属", "其他材料与配套")
             or k in (new_l2, new_l3)}
        d.setdefault(new_l2, descs.get(new_l2) or "")
        d.setdefault(new_l3, descs.get(new_l3) or (NEW_L3_DESC if new_l3 == NEW_L3 else ""))
        new["concept_desc"] = d
        rs = {k: v for k, v in (new.get("concept_reason") or {}).items()
              if k.split("|")[0].split("-")[0] not in ("工业金属", "稀有金属", "其他材料与配套")}
        rs[f"{new_l2}|{new_l3}"] = f"{reason}（原标签系 2026-12-05 legacy 行业名关键词映射，2026-12-06 纠正）"
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": before, "to": f"{new_l2}|{new_l3}"}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec["name"], "from": before, "to": new_l3,
                      "reason": reason})
        print(f"  ✔ {code} {rec['name']}: {before} → {new_l3}")

    print(f"共 {len(audit)} 只；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply or not audit:
        return
    if NEW_L3 not in descs:
        descs[NEW_L3] = NEW_L3_DESC
        DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  新三级已登记：{NEW_L3}")
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_nonferrous_fix_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "nonferrous_autofill_fix_20261206.json"
    fp.write_text(json.dumps({"at": now, "new_l3": NEW_L3, "changes": audit,
                              "backup": str(bak)}, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
