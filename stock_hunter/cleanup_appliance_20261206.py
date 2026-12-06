# -*- coding: utf-8 -*-
"""大消费-家电 69 只细分（2026-12-06，第十五批）。

`家电-白电` 34 只里混着 24 家零部件供应商；`小家电` 里混着零部件、厨电、黑色家电、
个护按摩与白电品牌。按东财行业链 + 业务归位：

  · 新增 `家电-零部件`（压缩机/电机/控制器/阀件/面板/结构件）；
  · 新增 `家电-黑色家电`（彩电/机顶盒/智能视听）；
  · 修正小类：亿田→厨电、荣泰→个护、石头→小家电、澳柯玛→白电、四川长虹/九联/兆驰→黑色家电。

用法：
    python stock_hunter/cleanup_appliance_20261206.py            # dry-run
    python stock_hunter/cleanup_appliance_20261206.py --apply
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
MARK = "appliance_split_20261206"

NEW_DESC = {
    "家电-零部件": "压缩机、电机、控制器、阀件、面板与结构件等家电零部件。",
    "家电-黑色家电": "彩电、机顶盒与智能视听终端。",
}

# 目标三级 → 代码（代码必须恰好覆盖当前家电成员）
GROUPS = {
    "家电-零部件": [
        "000404", "002011", "002290", "002402", "002676", "002860", "003028",
        "300217", "300279", "301008", "301135", "301252", "301280", "600619",
        "601956", "603075", "603150", "603311", "603320", "603519", "603578",
        "603657", "603677", "920108", "920641", "920699", "920718", "920768",
    ],
    "家电-黑色家电": ["002429", "600839", "688609"],
    "家电-白电": ["000521", "000921", "001387", "002668", "600336", "600854",
                 "600983"],
    "家电-厨电": ["002035", "002508", "002543", "002677", "300894", "300911",
                 "603551"],
    "家电-个护电器": ["002614", "300247", "603579", "603868", "688793", "920199"],
    "家电-小家电": [
        "001259", "002032", "002242", "002705", "002959", "003023", "300272",
        "300824", "301187", "301332", "603215", "603219", "603355", "603486",
        "605555", "688169", "920081", "920926",
    ],
}

OLD_BY_CODE = {}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i
    return None


def current_members(data):
    out = set()
    for c, r in data.items():
        if not isinstance(r, dict):
            continue
        for i in range(1, 10):
            if r.get(f"category{i}") == "大消费":
                for s in _split(r.get(f"concept{i}")):
                    if s.startswith("家电-"):
                        OLD_BY_CODE[c] = s
                        out.add(c)
                        break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    all_desc = {**descs, **NEW_DESC}

    current = current_members(data)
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
            idx = _slot(rec, "大消费")
            segs = _split(rec.get(f"concept{idx}"))
            old = OLD_BY_CODE[code]
            segs.remove(old)
            if "家电" not in segs:
                segs.append("家电")
            if l3 not in segs:
                segs.append(l3)
            segs = [s for s in segs
                    if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
            rec[f"concept{idx}"] = "|".join(segs)
            d = dict(rec.get("concept_desc") or {})
            for piece in ("家电", l3):
                if piece in all_desc:
                    d.setdefault(piece, all_desc[piece])
            rec["concept_desc"] = d
            rec.setdefault("concept_reason", {})[f"家电|{l3}"] = \
                f"{rec.get('name')}：{l3.split('-')[-1]}（2026-12-06 家电细分）"
            rec[MARK] = {"at": now, "from": old, "to": l3}
            rec["updated_at"] = now
            audit.append({"code": code, "name": rec.get("name"),
                          "from": old, "to": l3})
            print(f"  {code} {rec.get('name')}: {old} → {l3}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_appliance_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "appliance_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
