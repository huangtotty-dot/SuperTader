# -*- coding: utf-8 -*-
"""AI内容收尾：影视短剧拆广电 + 遗留错挂（2026-12-06，第十批）。

触发（owner）：「请继续」→ 完成 AI应用重构时列出的剩余可选项。

- `AI内容-影视短剧` 36 只里混着 7 家广电运营商/IPTV/视频平台 → 新建
  `AI内容-广电传媒`；
- 粤传媒（报业出版）、龙版传媒（出版）从影视短剧归出版；
- 北巴传媒（公交广告）归营销；
- 华是科技（智慧政务/系统集成）从影视短剧归 AI企业服务-政务；
- `AI内容-电视` 唯一成员新媒股份（IPTV）并入广电传媒，该三级清空（保留登记）。

用法：
    python stock_hunter/cleanup_ai_content_20261206.py            # dry-run
    python stock_hunter/cleanup_ai_content_20261206.py --apply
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
MARK = "ai_content_cleanup_20261206"

NEW_DESC = {
    "AI内容-广电传媒": "广播电视运营商、IPTV/OTT 与视频传媒平台。",
}

# (code, 旧三级, [(新二级, 新三级)…], 理由)
MOVES = [
    ("000156", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "华数传媒：广电网络与电视广播"),
    ("000665", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "湖北广电：广电网络运营商"),
    ("601929", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "吉视传媒：广电网络运营商"),
    ("301262", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "海看股份：山东 IPTV 新媒体"),
    ("600640", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "国脉文化：数字视频/传媒平台"),
    ("300413", "AI内容-影视短剧", [("AI内容", "AI内容-广电传媒")], "芒果超媒：芒果TV 长视频平台"),
    ("300770", "AI内容-电视", [("AI内容", "AI内容-广电传媒")], "新媒股份：广东 IPTV 新媒体"),
    ("002181", "AI内容-影视短剧", [("AI内容", "AI内容-出版")], "粤传媒：广州日报报业/出版"),
    ("605577", "AI内容-影视短剧", [("AI内容", "AI内容-出版")], "龙版传媒：黑龙江出版"),
    ("600386", "AI内容-影视短剧", [("AI内容", "AI内容-营销")], "北巴传媒：公交广告传媒"),
    ("301218", "AI内容-影视短剧", [("AI企业服务", "AI企业服务-政务")], "华是科技：智慧政务/系统集成"),
]


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _ai_slot(rec):
    for i in range(1, 10):
        if rec.get(f"category{i}") == "AI应用":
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

    for code, old, pairs, why in MOVES:
        rec = data[code]
        idx = _ai_slot(rec)
        if idx is None or old not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在 {old}")
        for _, l3 in pairs:
            if l3 not in all_desc:
                raise SystemExit(f"新三级未登记：{l3}")

    audit = []
    for code, old, pairs, why in MOVES:
        rec = data[code]
        idx = _ai_slot(rec)
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(old)
        for l2, l3 in pairs:
            if l2 not in segs:
                segs.append(l2)
            if l3 not in segs:
                segs.append(l3)
        segs = _prune_l2(segs)
        rec[f"concept{idx}"] = "|".join(segs)
        desc = dict(rec.get("concept_desc") or {})
        for l2, l3 in pairs:
            if l2 in all_desc:
                desc.setdefault(l2, all_desc[l2])
            desc.setdefault(l3, all_desc[l3])
        rec["concept_desc"] = desc
        rec.setdefault("concept_reason", {})[f"{pairs[0][0]}|{pairs[0][1]}"] = \
            f"{why}（2026-12-06 AI内容收尾）"
        rec[MARK] = {"at": now, "why": why}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"), "from": old,
                      "to": pairs[0][1], "why": why})
        print(f"  {code} {rec.get('name')}: {old} → {pairs[0][1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_ai_content_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    descs.update(NEW_DESC)
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "ai_content_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
