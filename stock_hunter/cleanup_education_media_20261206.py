# -*- coding: utf-8 -*-
"""教育传媒收尾：人力资源两只归专业服务（2026-12-06，第十三批）。

科锐国际（300662）、外服控股（600662）在 `教育传媒-影视营销`，实为人力资源服务，
归 `专业服务-人力与商务-人力资源`。兰生股份/锋尚文化（会展/舞美）无对应三级，暂留。

用法：
    python stock_hunter/cleanup_education_media_20261206.py            # dry-run
    python stock_hunter/cleanup_education_media_20261206.py --apply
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
MARK = "education_media_cleanup_20261206"

MOVES = [
    ("300662", "大消费", "教育传媒-影视营销", "专业服务",
     ["人力与商务", "人力与商务-人力资源"], "科锐国际：猎头/灵活用工"),
    ("600662", "大消费", "教育传媒-影视营销", "专业服务",
     ["人力与商务", "人力与商务-人力资源"], "外服控股：上海外服人力资源"),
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
    descs = json.loads((ROOT / "config" / "concept_desc.json").read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    audit = []
    for code, src, old, board, segs, why in MOVES:
        rec = data[code]
        idx = _slot(rec, src)
        if idx is None or old not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在 {src}/{old}")
        seg = _split(rec.get(f"concept{idx}"))
        seg.remove(old)
        seg = [s for s in seg
               if "-" in s or any(o.startswith(s + "-") for o in seg if o != s)]
        if seg:
            rec[f"concept{idx}"] = "|".join(seg)
        else:
            rec.pop(f"category{idx}", None)
            rec.pop(f"concept{idx}", None)
        tidx = _slot(rec, board)
        if tidx is not None:
            cur = _split(rec.get(f"concept{tidx}"))
            cur += [s for s in segs if s not in cur]
            rec[f"concept{tidx}"] = "|".join(cur)
        else:
            free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
            rec[f"category{free}"] = board
            rec[f"concept{free}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in segs:
            if piece in descs:
                d.setdefault(piece, descs[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{segs[0]}|{segs[1]}"] = \
            f"{why}（2026-12-06 教育传媒收尾）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"),
                      "from": f"{src}/{old}", "to": f"{board}/{segs[-1]}", "why": why})
        print(f"  {code} {rec.get('name')}: {src}/{old} → {board}/{segs[-1]}")
    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_edu_media_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "education_media_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
