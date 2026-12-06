# -*- coding: utf-8 -*-
"""医药-医疗服务 26 只细分（2026-12-06，第二十二批）。

`医药商业与服务-医疗服务` 26 只分为：专科医院 16、第三方诊断 7、其他医疗服务 3。

用法：
    python stock_hunter/cleanup_medical_services_20261206.py            # dry-run
    python stock_hunter/cleanup_medical_services_20261206.py --apply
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
MARK = "medical_services_split_20261206"
OLD = "医药商业与服务-医疗服务"

NEW_DESC = {
    "医药商业与服务-专科医院": "眼科、口腔、肿瘤、神经等专科连锁医院。",
    "医药商业与服务-第三方诊断": "ICL（Independent Clinical Laboratory，独立医学实验室）"
                                 "第三方医学检验与基因检测服务。",
    "医药商业与服务-其他医疗服务": "干细胞、肝病设备服务与数字医疗等。",
}

GROUPS = {
    "医药商业与服务-专科医院": [
        "000516", "002044", "002172", "002173", "002219", "002524", "002612",
        "002622", "300015", "300143", "301103", "301239", "301267", "301293",
        "600763", "600327",
    ],
    "医药商业与服务-第三方诊断": [
        "000710", "300244", "300676", "301060", "603108", "603882", "688315",
    ],
    "医药商业与服务-其他医疗服务": ["000504", "300049", "920670"],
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
                   r.get(f"category{i}") == "医药" and OLD in _split(r.get(f"concept{i}"))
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
            idx = _slot(rec, "医药")
            segs = _split(rec.get(f"concept{idx}"))
            segs.remove(OLD)
            if "医药商业与服务" not in segs:
                segs.append("医药商业与服务")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("医药商业与服务", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"医药商业与服务|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 医疗服务细分）"
            rec[MARK] = {"at": now, "from": OLD, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_med_svc_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "medical_services_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
