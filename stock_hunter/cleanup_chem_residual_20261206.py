# -*- coding: utf-8 -*-
"""化工-基础与中间体 73 只细分（2026-12-06，第二十一批）。

`精细化工-基础与中间体` 剩余 73 只按业务分为：
催化剂与吸附 7、塑料助剂与表面活性剂 21、氟化工 2、树脂与功能材料 7、
基础与中间体 32；另 4 只归入既有涂料/染料助剂三级。

用法：
    python stock_hunter/cleanup_chem_residual_20261206.py            # dry-run
    python stock_hunter/cleanup_chem_residual_20261206.py --apply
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
MARK = "chem_residual_split_20261206"
OLD = "精细化工-基础与中间体"

NEW_DESC = {
    "精细化工-催化剂与吸附材料": "贵金属/分子筛催化剂与活性炭吸附材料。",
    "精细化工-塑料助剂与表面活性剂": "抗氧剂、光稳定剂、阻燃剂、增塑剂与表面活性剂。",
    "精细化工-氟化工": "含氟制冷剂、含氟聚合物与氟精细化学品。",
    "精细化工-树脂与功能材料": "环氧/聚醚/氯醋树脂、生物基材料与功能填料。",
}

GROUPS = {
    "精细化工-催化剂与吸附材料": [
        "688269", "688267", "920974", "603120", "688357", "920832", "300174",
    ],
    "精细化工-塑料助剂与表面活性剂": [
        "300596", "603065", "301100", "300910", "688625", "603255", "603285",
        "603010", "603181", "300610", "301212", "603276", "603125", "688350",
        "920957", "920471", "002453", "300641", "001218", "920193", "301059",
        "002809", "603217",
    ],
    "精细化工-氟化工": ["600378", "603310"],
    "精细化工-树脂与功能材料": [
        "001255", "002802", "603722", "603928", "301518", "688065", "688300",
        "002810",
    ],
    "精细化工-基础与中间体": [
        "000691", "000881", "001217", "001296", "001358", "002455", "002469",
        "002476", "002648", "002748", "300072", "300405", "300721", "300927",
        "301118", "301617", "600165", "600273", "600500", "600610", "600800",
        "600955", "603938", "920015", "920033", "920038", "920099", "920304",
        "920519",
    ],
}

# 归入既有三级
EXISTING = [
    ("300665", "涂料与电子化学品-涂料与颜料", "飞鹿股份：涂料"),
    ("301209", "涂料与电子化学品-涂料与颜料", "联合化学：涂料油墨"),
    ("300637", "涂料与电子化学品-涂料与颜料", "扬帆新材：光引发剂/UV 涂料"),
    ("300535", "精细化工-染料与助剂", "达威股份：皮革化学品"),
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
                   r.get(f"category{i}") == "化工" and OLD in _split(r.get(f"concept{i}"))
                   for i in range(1, 10))}
    assigned = [c for g in GROUPS.values() for c in g] + [c for c, *_ in EXISTING]
    assert len(assigned) == len(set(assigned)), "分组重复"
    if set(assigned) != current:
        raise SystemExit(f"覆盖不闭合：多 {sorted(set(assigned)-current)}，"
                         f"少 {sorted(current-set(assigned))}")
    for l3 in list(GROUPS) + [x[1] for x in EXISTING]:
        if l3 not in all_desc:
            raise SystemExit(f"目标三级未登记：{l3}")

    audit = []
    for l3, codes in GROUPS.items():
        for code in codes:
            rec = data[code]
            idx = _slot(rec, "化工")
            segs = _split(rec.get(f"concept{idx}"))
            segs.remove(OLD)
            if "精细化工" not in segs:
                segs.append("精细化工")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("精细化工", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"精细化工|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 化工中间体细分）"
            rec[MARK] = {"at": now, "from": OLD, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    for code, l3, why in EXISTING:
        rec = data[code]
        idx = _slot(rec, "化工")
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(OLD)
        if l3 not in segs:
            segs.append(l3)
        segs = [s for s in segs
                if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
        rec[f"concept{idx}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        d.setdefault(l3, all_desc[l3])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"精细化工|{l3}"] = \
            f"{why}（2026-12-06 化工中间体细分）"
        rec[MARK] = {"at": now, "from": OLD, "to": l3}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
        print(f"  {code} {rec.get('name')}: → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_chem_res_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "chem_residual_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
