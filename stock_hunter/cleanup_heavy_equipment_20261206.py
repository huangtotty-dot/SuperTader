# -*- coding: utf-8 -*-
"""通用机械-重型装备 98 只细分（2026-12-06，第十七批）。

`重型与搬运装备-重型装备` 98 只按 EM 行业链分为：
工程机械 20、能源与矿山装备 26、纺织机械 9、印刷包装机械 11、其他专用装备 32。

用法：
    python stock_hunter/cleanup_heavy_equipment_20261206.py            # dry-run
    python stock_hunter/cleanup_heavy_equipment_20261206.py --apply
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
MARK = "heavy_equipment_split_20261206"
OLD = "重型与搬运装备-重型装备"

NEW_DESC = {
    "重型与搬运装备-工程机械": "挖掘机、起重机、路面与桩工机械及零部件。",
    "重型与搬运装备-能源与矿山装备": "煤机、矿山、油气与能源重型装备。",
    "重型与搬运装备-纺织机械": "纺织、化纤与印染设备。",
    "重型与搬运装备-印刷包装机械": "印刷、标签与包装/灌装设备。",
    "重型与搬运装备-其他专用装备": "机床、注塑、焊接、清洗、制药、文旅等专用装备。",
}

GROUPS = {
    "重型与搬运装备-工程机械": [
        "000425", "000528", "000680", "300103", "300201", "600815", "600984",
        "603280", "603338", "688425", "920101", "920599", "920706", "920174",
        "001226", "920245", "920839", "920942", "605389", "600528",
    ],
    "重型与搬运装备-能源与矿山装备": [
        "002204", "002255", "002526", "002535", "002564", "300092", "300099",
        "300837", "300865", "300950", "600262", "600582", "600980", "601399",
        "601717", "603012", "603169", "688420", "688633", "920126", "920781",
        "301601", "600860", "001332", "001277", "300818",
    ],
    "重型与搬运装备-纺织机械": [
        "002021", "002722", "003036", "301053", "600232", "600545", "603095",
        "688789", "920093",
    ],
    "重型与搬运装备-印刷包装机械": [
        "001256", "300195", "300509", "300512", "300521", "301105", "301138",
        "920553", "920810", "002209", "300382",
    ],
    "重型与搬运装备-其他专用装备": [
        "002073", "002337", "002613", "002833", "300154", "300193", "300293",
        "300307", "300402", "300412", "300415", "300756", "300823", "300902",
        "301079", "600444", "600817", "603076", "603081", "603135", "603273",
        "603289", "688092", "920025", "920061", "920091", "920229", "920284",
        "920856", "920870", "001395", "000856",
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
            if "重型与搬运装备" not in segs:
                segs.append("重型与搬运装备")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("重型与搬运装备", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"重型与搬运装备|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 重型装备细分）"
            rec[MARK] = {"at": now, "from": OLD, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_heavy_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "heavy_equipment_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
