# -*- coding: utf-8 -*-
"""通用机械-精密件与仪器 50 只细分（2026-12-06，第二十批）。

`基础件与工具-精密件与仪器` 50 只按 EM 行业链分为：
仪器仪表 36（分析/检测/测量/实验仪器）与精密零部件 14（精密加工/FA/制动器）。

用法：
    python stock_hunter/cleanup_instruments_20261206.py            # dry-run
    python stock_hunter/cleanup_instruments_20261206.py --apply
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
MARK = "instruments_split_20261206"
OLD = "基础件与工具-精密件与仪器"

NEW_DESC = {
    "基础件与工具-仪器仪表": "分析、检测、测量与实验仪器仪表。",
    "基础件与工具-精密零部件": "精密加工件、FA 零部件、制动器与专用精密组件。",
}

GROUPS = {
    "基础件与工具-仪器仪表": [
        "300112", "300203", "300306", "300341", "300417", "300466", "300515",
        "300553", "300557", "300572", "300667", "300720", "301129", "301689",
        "603100", "688056", "688112", "688115", "688283", "688583", "688600",
        "688628", "688768", "688808", "920363", "920407", "920476", "920509",
        "920651", "920685", "920879", "920961",
        "002690", "301360", "301598", "688113",
    ],
    "基础件与工具-精密零部件": [
        "001268", "300095", "300813", "300971", "301028", "301029", "301392",
        "301616", "605286", "920117", "920177", "920510", "920833", "920950",
    ],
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
    all_desc = {**descs, **NEW_DESC}

    current = {c for c, r in data.items()
               if isinstance(r, dict) and any(
                   r.get(f"category{i}") == "通用机械" and OLD in _split(r.get(f"concept{i}"))
                   for i in range(1, 10))}
    assigned = [c for g in GROUPS.values() for c in g]
    assert len(assigned) == len(set(assigned)), "分组重复"
    if set(assigned) != current:
        raise SystemExit(f"覆盖不闭合：多 {sorted(set(assigned)-current)}，"
                         f"少 {sorted(current-set(assigned))}")
    for l3 in GROUPS:
        if l3 not in all_desc:
            raise SystemExit(f"新三级未登记：{l3}")

    audit = []
    for l3, codes in GROUPS.items():
        for code in codes:
            rec = data[code]
            idx = _slot(rec, "通用机械")
            segs = _split(rec.get(f"concept{idx}"))
            segs.remove(OLD)
            if "基础件与工具" not in segs:
                segs.append("基础件与工具")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("基础件与工具", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"基础件与工具|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 精密件与仪器细分）"
            rec[MARK] = {"at": now, "from": OLD, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_instruments_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "instruments_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
