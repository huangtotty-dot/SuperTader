# -*- coding: utf-8 -*-
"""中洲特材（300963）板块纠错（2026-12-06）。

owner：「查下中州特材看看它准确属于哪个概念」。

查证（2025 年年度报告，2026-04 披露）：
  · 上海中洲特种合金材料，主营**高温耐蚀合金**（高温合金＋耐蚀合金）：镍基/钴基/铁基/铜基，
    牌号 300 余种，形态为铸件、锻件、焊材与堆焊；
  · 2025 营收 9.11 亿元（-15.30%），全部来自「高温合金材料及制品」这一个行业口径：
      变形高温耐蚀合金 4.50 亿（49.41%）
      铸造高温耐蚀合金 2.71 亿（29.78%）
      特种合金焊材     1.66 亿（18.20%）
  · 下游：石化、核电、新能源、海工、船舶（核电＋新能源＋海工合计 23.93%），
    公司自述**民用定位**，与军工系高温合金企业差异化竞争。

改前标签：`有色金属 / 工业金属|工业金属-铝`，理由「中洲特材：铝。」
  —— 2026-12-05 按 legacy 行业名「有色金属冶炼和压延加工业」关键词映射到「铝」，
  但公司不做电解铝/铝加工，产品是镍钴基高温耐蚀合金。

本次改动（单票）：
  · 工业金属-铝 → `有色金属 / 其他材料与配套|其他材料与配套-金属新材料`；
  · 不加「军工/高温合金与钛材」——公司自述民用定位，军工标签需军工业务边界；
  · 记录 concept_desc / concept_reason / 标记 `zhongzhou_board_fix_20261206`。

用法：
    python stock_hunter/fix_zhongzhou_300963_20261206.py            # dry-run
    python stock_hunter/fix_zhongzhou_300963_20261206.py --apply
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

CODE = "300963"
MARK = "zhongzhou_board_fix_20261206"
BOARD, L2, L3 = "有色金属", "其他材料与配套", "其他材料与配套-金属新材料"
SLOT = f"{L2}|{L3}"
DROP_KEY = "工业金属|工业金属-铝"

REASON = ("中洲特材（300963）：主营高温耐蚀合金（镍基/钴基/铁基/铜基），"
          "2025 年营收 9.11 亿元全部来自高温合金材料及制品——变形高温耐蚀合金 49.41%、"
          "铸造高温耐蚀合金 29.78%、特种合金焊材 18.20%；下游石化/核电/新能源/海工，"
          "公司自述民用定位 ⇒ 归金属新材料，而非工业金属-铝（原标签系 legacy 行业名关键词映射）。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    rec = data.get(CODE)
    if not isinstance(rec, dict):
        raise SystemExit(f"缺少记录 {CODE}")
    print("改前：", [(rec.get(f"category{i}"), rec.get(f"concept{i}"))
                    for i in range(1, 10) if rec.get(f"category{i}")])

    slots = []
    for i in range(1, 10):
        cat = rec.get(f"category{i}")
        if not cat:
            continue
        cons = [c for c in str(rec.get(f"concept{i}") or "").split("|") if c]
        if cat == BOARD:
            # concept{i} 是「L2|L2-L3」拼接串，逐段过滤（不能拿整串比较）
            cons = [c for c in cons if not c.startswith("工业金属")]
            if SLOT not in cons:
                cons.append(SLOT)
        slots.append((cat, cons))
    if not any(cat == BOARD for cat, _ in slots):
        slots.append((BOARD, [SLOT]))

    new = {k: v for k, v in rec.items()
           if not (k.startswith("category") and k[8:].isdigit())
           and not (k.startswith("concept") and k[7:].isdigit())}
    for n, (cat, cons) in enumerate(slots, 1):
        new[f"category{n}"] = cat
        new[f"concept{n}"] = "|".join(cons)
    new["category"] = new.get("category1", "")
    new["concept"] = new.get("concept1", "")
    d = {k: v for k, v in (new.get("concept_desc") or {}).items()
         if not k.startswith("工业金属")}
    d.setdefault(L2, descs.get(L2, ""))
    d.setdefault(L3, descs.get(L3, ""))
    new["concept_desc"] = d
    rs = {k: v for k, v in (new.get("concept_reason") or {}).items() if k != DROP_KEY}
    rs[SLOT] = REASON
    new["concept_reason"] = rs
    new[MARK] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                 "from": DROP_KEY, "to": SLOT,
                 "evidence": "2025 年报：高温合金材料及制品占收入 100%"}
    new["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data[CODE] = new
    print("改后：", [(new.get(f"category{i}"), new.get(f"concept{i}"))
                    for i in range(1, 10) if new.get(f"category{i}")])

    if not args.apply:
        print("dry-run（加 --apply 写入）")
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_zhongzhou_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "zhongzhou_board_fix_20261206.json"
    fp.write_text(json.dumps({"code": CODE, "from": DROP_KEY, "to": SLOT, "reason": REASON,
                              "backup": str(bak)}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
