# -*- coding: utf-8 -*-
"""大消费-商贸零售细分（2026-12-06，第十一批）。

触发（owner）：「请继续」→ 候选清单第一位「大消费-商贸零售 145 只（免税/百货/批发/文旅混编）」。

`商贸零售-百货零售` 原来 61 只，实际混着四类业态：
  · 超市/便利店 6 只；
  · 跨境电商与电商服务 11 只；
  · 专业连锁（母婴/家居/汽车经销/电子卖场）7 只；
  · 百货商场 32 只（保留）。
另有：农产品（农批市场）→ `农批市场`；彩虹集团（个护小家电）→ `家电-小家电`；
夜光明（反光材料/纺织辅料）→ `服装化妆品-服装`；东华能源（LPG/PDH 炼化）出板 → 石油。

用法：
    python stock_hunter/cleanup_retail_20261206.py            # dry-run
    python stock_hunter/cleanup_retail_20261206.py --apply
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
MARK = "retail_split_20261206"

NEW_DESC = {
    "商贸零售-超市连锁": "超市、便利店与社区连锁零售。",
    "商贸零售-跨境电商": "跨境电商与电商服务/代运营。",
    "商贸零售-专业连锁": "母婴、家居、汽车经销等专业连锁与卖场。",
    "商贸零售": "商贸零售：包含百货、超市、跨境电商、专业连锁、免税、农批市场、"
                "文化用品、文旅等。",
}

# (code, 旧三级, 新二级, 新三级, 理由)
INBOARD = [
    # 超市/便利店
    ("002251", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "步步高：超市+百货（超市为主）"),
    ("002697", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "红旗连锁：便利店连锁"),
    ("601116", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "三江购物：社区超市"),
    ("601933", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "永辉超市：连锁超市"),
    ("603708", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "家家悦：连锁超市"),
    ("605188", "商贸零售-百货零售", "商贸零售", "商贸零售-超市连锁", "国光连锁：连锁超市"),
    # 跨境电商/电商服务
    ("002127", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "南极电商：品牌授权与电商服务"),
    ("002640", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "跨境通：跨境电商"),
    ("002803", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "吉宏股份：跨境电商+包装"),
    ("300464", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "星徽股份：跨境电商"),
    ("300592", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "华凯易佰：跨境电商"),
    ("301001", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "凯淳股份：电商代运营"),
    ("301381", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "赛维时代：跨境电商"),
    ("301558", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "三态股份：跨境电商"),
    ("600539", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "狮头股份：电商服务"),
    ("605136", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "丽人丽妆：电商代运营"),
    ("920065", "商贸零售-百货零售", "商贸零售", "商贸零售-跨境电商", "千岸科技：跨境电商"),
    # 专业连锁
    ("000058", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "深赛格：赛格电子市场"),
    ("000757", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "浩物股份：汽车综合服务"),
    ("000785", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "居然智家：家居连锁卖场"),
    ("301078", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "孩子王：母婴专业连锁"),
    ("600653", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "申华控股：汽车经销商"),
    ("603214", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "爱婴室：母婴专业连锁"),
    ("920030", "商贸零售-百货零售", "商贸零售", "商贸零售-专业连锁", "德众汽车：汽车经销商"),
    # 板内其它 L3
    ("000061", "商贸零售-百货零售", "商贸零售", "商贸零售-农批市场", "农产品：农产品批发市场"),
    ("003023", "商贸零售-百货零售", "家电", "家电-小家电", "彩虹集团：电热毯/个护小家电"),
    ("920527", "商贸零售-百货零售", "服装化妆品", "服装化妆品-服装", "夜光明：反光材料/纺织辅料"),
]

# 出板（大消费 → 其它板块）
OUT = [
    ("002221", "石油", ["炼化与贸易", "炼化与贸易-炼油化工"],
     "东华能源：LPG 进口与 PDH 丙烷脱氢（炼化，非消费零售）"),
]


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i
    return None


def _prune_l2(segs):
    return [s for s in segs
            if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    all_desc = {**descs, **NEW_DESC}

    for code, old, l2, l3, why in INBOARD:
        rec = data.get(code) or {}
        idx = _slot(rec, "大消费")
        if idx is None or old not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在 {old}")
        if l3 not in all_desc:
            raise SystemExit(f"新三级未登记：{l3}")
    for code, board, segs, why in OUT:
        if code not in data:
            raise SystemExit(f"缺记录 {code}")
        for s in segs:
            if "-" in s and s not in all_desc:
                raise SystemExit(f"目标三级未登记：{s}")

    audit = []
    for code, old, l2, l3, why in INBOARD:
        rec = data[code]
        idx = _slot(rec, "大消费")
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(old)
        if l2 not in segs:
            segs.append(l2)
        if l3 not in segs:
            segs.append(l3)
        segs = _prune_l2(segs)
        rec[f"concept{idx}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            if piece in all_desc:
                d.setdefault(piece, all_desc[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = \
            f"{why}（2026-12-06 商贸零售细分）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": old,
                      "to": l3, "why": why})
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
            f"{why}（2026-12-06 商贸零售细分）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"), "from": "大消费",
                      "to": f"{board}/{segs[-1]}", "why": why})
        print(f"  {code} {rec.get('name')}: 大消费 → {board}/{segs[-1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_retail_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "retail_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
