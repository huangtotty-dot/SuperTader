# -*- coding: utf-8 -*-
"""医药-化学制药 101 只归组（2026-12-06，第十六批）。

按东财行业链复核：
  · 7 只原料药 → `创新药与生物制药-原料药`；
  · 11 只创新生物科技（-U/创新药企）→ `创新药与生物制药-创新药`；
  · 四环生物（其他生物制品）→ `生物药`；
  · 绿康生化（动物保健）→ 大农业`饲料与动保-动物保健`；
  · 兄弟科技（食品/饲料添加剂、维生素）→ 化工`精细化工-农化与添加剂`。

用法：
    python stock_hunter/cleanup_pharma_20261206.py            # dry-run
    python stock_hunter/cleanup_pharma_20261206.py --apply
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
MARK = "pharma_cleanup_20261206"
CHEM = "创新药与生物制药-化学制药"

# 医药板内：代码 → (目标三级, 理由)
INBOARD = {
    "000739": ("创新药与生物制药-原料药", "普洛药业：原料药+CDMO"),
    "002365": ("创新药与生物制药-原料药", "永安药业：牛磺酸原料药"),
    "301211": ("创新药与生物制药-原料药", "亨迪药业：布洛芬原料药"),
    "600216": ("创新药与生物制药-原料药", "浙江医药：维生素/原料药"),
    "600488": ("创新药与生物制药-原料药", "津药药业：原料药与制剂"),
    "605116": ("创新药与生物制药-原料药", "奥锐特：原料药与中间体"),
    "605177": ("创新药与生物制药-原料药", "东亚药业：原料药"),
    "688176": ("创新药与生物制药-创新药", "亚虹医药-U：创新药"),
    "688197": ("创新药与生物制药-创新药", "首药控股-U：创新药"),
    "688221": ("创新药与生物制药-创新药", "前沿生物-U：创新药"),
    "688302": ("创新药与生物制药-创新药", "海创药业-U：创新药"),
    "688373": ("创新药与生物制药-创新药", "盟科药业-U：创新药"),
    "688382": ("创新药与生物制药-创新药", "益方生物-U：创新药"),
    "688759": ("创新药与生物制药-创新药", "必贝特-U：创新药"),
    "688837": ("创新药与生物制药-创新药", "信诺维：创新药"),
    "688428": ("创新药与生物制药-创新药", "诺诚健华：创新药"),
    "688321": ("创新药与生物制药-创新药", "微芯生物：创新药"),
    "688578": ("创新药与生物制药-创新药", "艾力斯：创新药"),
    "000518": ("创新药与生物制药-生物药", "四环生物：生物制品"),
}

# 出板：代码 → (目标板块, 目标分段, 理由)
OUT = {
    "002868": ("大农业", ["饲料与动保", "饲料与动保-动物保健"],
               "绿康生化：动物保健（兽药/饲料添加剂）"),
    "002562": ("化工", ["精细化工", "精细化工-农化与添加剂"],
               "兄弟科技：维生素/食品饲料添加剂"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    for code, (l3, why) in INBOARD.items():
        rec = data.get(code) or {}
        idx = _slot(rec, "医药")
        if idx is None or CHEM not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在化学制药")
        if l3 not in descs:
            raise SystemExit(f"目标三级未登记：{l3}")
    for code, (board, segs, why) in OUT.items():
        for s in segs:
            if "-" in s and s not in descs:
                raise SystemExit(f"目标三级未登记：{s}")

    audit = []
    for code, (l3, why) in INBOARD.items():
        rec = data[code]
        idx = _slot(rec, "医药")
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(CHEM)
        l2 = "创新药与生物制药"
        if l2 not in segs:
            segs.append(l2)
        if l3 not in segs:
            segs.append(l3)
        rec[f"concept{idx}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        d.setdefault(l3, descs.get(l3, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = \
            f"{why}（2026-12-06 化学制药归组）"
        rec[MARK] = {"at": now, "from": CHEM, "to": l3}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": CHEM, "to": l3})
        print(f"  {code} {rec.get('name')}: → {l3}")

    for code, (board, segs, why) in OUT.items():
        rec = data[code]
        for i in range(1, 10):
            if rec.get(f"category{i}") == "医药":
                rec.pop(f"category{i}", None)
                rec.pop(f"concept{i}", None)
        idx = _slot(rec, board)
        if idx is not None:
            cur = _split(rec.get(f"concept{idx}"))
            cur += [s for s in segs if s not in cur]
            rec[f"concept{idx}"] = "|".join(cur)
        else:
            free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
            rec[f"category{free}"] = board
            rec[f"concept{free}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in segs:
            d.setdefault(piece, descs.get(piece, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{segs[0]}|{segs[1]}"] = \
            f"{why}（2026-12-06 化学制药归组）"
        rec[MARK] = {"at": now, "from": "医药/化学制药", "to": f"{board}/{segs[-1]}"}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"),
                      "from": "医药/化学制药", "to": f"{board}/{segs[-1]}"})
        print(f"  {code} {rec.get('name')}: 医药 → {board}/{segs[-1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_pharma_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "pharma_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
