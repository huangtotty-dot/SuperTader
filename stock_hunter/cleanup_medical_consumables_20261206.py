# -*- coding: utf-8 -*-
"""医药-医疗耗材 54 只细分（2026-12-06，第十九批）。

`医疗器械与诊断-医疗耗材` 54 只按业务分为 8 组：骨科神外 11、心血管介入 9、
眼科医美 7、敷料防护 6、注射导管 10、血液净化 2、药包实验室 6、其他 2；
另国科恒泰（高值耗材流通）→ 医药商业与服务-医药流通。

用法：
    python stock_hunter/cleanup_medical_consumables_20261206.py            # dry-run
    python stock_hunter/cleanup_medical_consumables_20261206.py --apply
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
MARK = "medical_consumables_split_20261206"
OLD = "医疗器械与诊断-医疗耗材"

NEW_DESC = {
    "医疗器械与诊断-骨科与神外耗材": "骨科植入、脊柱关节、颅骨与神外耗材。",
    "医疗器械与诊断-心血管与介入耗材": "支架、瓣膜、电生理与内镜介入耗材。",
    "医疗器械与诊断-眼科与医美耗材": "人工晶体、OK 镜、玻尿酸与医美填充。",
    "医疗器械与诊断-医用敷料与防护": "伤口敷料、口罩手套与防护耗材。",
    "医疗器械与诊断-注射穿刺与导管": "注射器、穿刺针、输液器与医用导管。",
    "医疗器械与诊断-血液净化耗材": "血液灌流、透析器与血液净化耗材。",
    "医疗器械与诊断-药用包装与实验室耗材": "药用玻璃/胶塞、实验室与诊断耗材。",
    "医疗器械与诊断-其他医疗耗材": "口腔修复、放疗定位等其他耗材。",
}

GROUPS = {
    "医疗器械与诊断-骨科与神外耗材": [
        "002901", "688161", "688085", "688236", "688613", "688314", "301033",
        "300653", "300238", "688576", "920180",
    ],
    "医疗器械与诊断-心血管与介入耗材": [
        "300003", "688016", "688617", "688351", "688108", "688198", "688029",
        "688581", "688013",
    ],
    "医疗器械与诊断-眼科与医美耗材": [
        "300595", "688050", "300896", "688363", "688366", "920982", "920201",
    ],
    "医疗器械与诊断-医用敷料与防护": [
        "002950", "603301", "300677", "603205", "603880", "688151",
    ],
    "医疗器械与诊断-注射穿刺与导管": [
        "300453", "603987", "603309", "301097", "301122", "920069", "920166",
        "920050", "920268", "603222",
    ],
    "医疗器械与诊断-血液净化耗材": ["300529", "603014"],
    "医疗器械与诊断-药用包装与实验室耗材": [
        "301093", "301188", "600529", "688026", "300151", "605369",
    ],
    "医疗器械与诊断-其他医疗耗材": ["301580", "920072"],
}

OUT = [
    ("301370", "医药", ["医药商业与服务", "医药商业与服务-医药流通"],
     "国科恒泰：高值耗材流通服务"),
]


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
                   r.get(f"category{i}") == "医药" and OLD in _split(r.get(f"concept{i}"))
                   for i in range(1, 10))}
    assigned = [c for g in GROUPS.values() for c in g] + [c for c, *_ in OUT]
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
            idx = _slot(rec, "医药")
            segs = _split(rec.get(f"concept{idx}"))
            segs.remove(OLD)
            if "医疗器械与诊断" not in segs:
                segs.append("医疗器械与诊断")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("医疗器械与诊断", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"医疗器械与诊断|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 医疗耗材细分）"
            rec[MARK] = {"at": now, "from": OLD, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    for code, board, segs, why in OUT:
        rec = data[code]
        idx = _slot(rec, "医药")
        cur = _split(rec.get(f"concept{idx}"))
        cur.remove(OLD)
        rec[f"concept{idx}"] = "|".join(cur)
        tidx = _slot(rec, board)
        if tidx is not None:
            t = _split(rec.get(f"concept{tidx}"))
            t += [s for s in segs if s not in t]
            rec[f"concept{tidx}"] = "|".join(t)
        else:
            free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
            rec[f"category{free}"] = board
            rec[f"concept{free}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in segs:
            if piece in all_desc:
                d.setdefault(piece, all_desc[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{segs[0]}|{segs[1]}"] = \
            f"{why}（2026-12-06 医疗耗材细分）"
        rec[MARK] = {"at": now, "from": OLD, "to": f"{board}/{segs[-1]}"}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"),
                      "from": OLD, "to": f"{board}/{segs[-1]}"})
        print(f"  {code} {rec.get('name')}: → {board}/{segs[-1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_med_cons_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "medical_consumables_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
