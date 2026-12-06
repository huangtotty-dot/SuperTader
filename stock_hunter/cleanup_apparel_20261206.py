# -*- coding: utf-8 -*-
"""大消费-服装 80 只细分（2026-12-06，第十四批）。

`服装化妆品-服装` 80 只混着品牌服饰、纺织制造（纱线/面料/印染/辅料/皮革/无纺布/
代工）、家纺、鞋帽箱包、户外运动五类；另有新经典（出版）误挂服装IP、地素时尚
应为品牌服饰、璞源材料（电池化学品）与金鹰股份（纺织机械）应出板。

用法：
    python stock_hunter/cleanup_apparel_20261206.py            # dry-run
    python stock_hunter/cleanup_apparel_20261206.py --apply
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
MARK = "apparel_split_20261206"
OLD = "服装化妆品-服装"

NEW_DESC = {
    "服装化妆品-品牌服饰": "男装、女装、休闲/童装与品牌服饰。",
    "服装化妆品-纺织制造": "纱线、面料、印染、辅料、皮革毛皮与代工制造。",
    "服装化妆品-家纺": "床上用品与家用纺织品。",
    "服装化妆品-鞋帽箱包": "鞋履、帽子、箱包与防护手套。",
    "服装化妆品-户外运动": "户外服饰、运动服装与户外装备。",
}

GROUPS = {
    "服装化妆品-品牌服饰": [
        "002029", "002154", "002269", "002563", "002687", "002832", "002875",
        "003016", "603808", "603839", "603877", "600398", "600400", "601566",
        "600137", "600630", "603518", "603511", "002656", "002762",
        "002763", "600177", "001209", "300840", "300901", "301276",
    ],
    "服装化妆品-纺织制造": [
        "000726", "000850", "000955", "001312", "001390", "002003", "002042",
        "002098", "002144", "002394", "002404", "002494", "002674", "300658",
        "300819", "300877", "300888", "300979", "301066", "600156", "600448",
        "600493", "601339", "603055", "603130", "603238", "603558", "603889",
        "605003", "605055", "605138", "605189", "920527",
    ],
    "服装化妆品-家纺": [
        "002293", "002327", "002397", "003041", "603365", "920262",
    ],
    "服装化妆品-鞋帽箱包": [
        "603001", "603116", "603608", "603958", "300577", "603665", "300952",
    ],
    "服装化妆品-户外运动": [
        "002780", "300005", "603908", "603307", "002486", "001234",
    ],
}

# 板内修正：新经典（出版）、地素时尚（品牌服饰）
INBOARD = [
    ("603096", "服装化妆品-服装IP", "教育传媒", "教育传媒-出版传媒", "新经典：图书出版"),
    ("603587", "服装化妆品-服装IP", "服装化妆品", "服装化妆品-品牌服饰", "地素时尚：女装品牌"),
]

# 出板
OUT = [
    ("603196", "电池", ["电解液与添加剂", "电解液与添加剂-电解质与添加剂"],
     "璞源材料：电池化学品（电解液/添加剂）"),
    ("600232", "通用机械", ["重型与搬运装备", "重型与搬运装备-重型装备"],
     "金鹰股份：纺织机械（麻纺设备）"),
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
                   r.get(f"category{i}") == "大消费" and OLD in _split(r.get(f"concept{i}"))
                   for i in range(1, 10))}
    assigned = [c for g in GROUPS.values() for c in g]
    assert len(assigned) == len(set(assigned)), "分组重复"
    expected = current - {c for c, *_ in OUT}
    if set(assigned) != expected:
        raise SystemExit(f"覆盖不闭合：多 {sorted(set(assigned)-expected)}，"
                         f"少 {sorted(expected-set(assigned))}")
    for l3 in GROUPS:
        if l3 not in all_desc:
            raise SystemExit(f"新三级未登记：{l3}")

    audit = []
    for l3, codes in GROUPS.items():
        for code in codes:
            rec = data[code]
            idx = _slot(rec, "大消费")
            segs = _split(rec.get(f"concept{idx}"))
            segs.remove(OLD)
            if "服装化妆品" not in segs:
                segs.append("服装化妆品")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("服装化妆品", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"服装化妆品|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 服装细分）"
            rec[MARK] = {"at": now, "l3": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"), "from": OLD,
                          "to": l3})
            print(f"  {code} {rec.get('name')}: → {l3}")

    for code, old, l2, l3, why in INBOARD:
        rec = data[code]
        idx = _slot(rec, "大消费")
        segs = _split(rec.get(f"concept{idx}"))
        if old not in segs:
            raise SystemExit(f"{code} 不在 {old}")
        segs.remove(old)
        if l2 not in segs:
            segs.append(l2)
        if l3 not in segs:
            segs.append(l3)
        segs = [s for s in segs
                if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
        rec[f"concept{idx}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            if piece in all_desc:
                d.setdefault(piece, all_desc[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = \
            f"{why}（2026-12-06 服装细分）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"),
                      "from": old, "to": l3, "why": why})
        print(f"  {code} {rec.get('name')}: {old} → {l3}")

    for code, board, segs, why in OUT:
        rec = data[code]
        for i in range(1, 10):
            if rec.get(f"category{i}") == "大消费":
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
            if piece in all_desc:
                d.setdefault(piece, all_desc[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{segs[0]}|{segs[1]}"] = \
            f"{why}（2026-12-06 服装细分）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"),
                      "from": "大消费/服装", "to": f"{board}/{segs[-1]}", "why": why})
        print(f"  {code} {rec.get('name')}: 大消费 → {board}/{segs[-1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_apparel_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "apparel_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
