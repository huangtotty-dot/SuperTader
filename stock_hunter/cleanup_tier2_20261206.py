# -*- coding: utf-8 -*-
"""残余板级错挂（第二层，2026-12-06，第六批）。

`report_board_conflicts_20261206.py` 里逐条复核后剩下的真错挂（规则误报已剔除）：
旧 taxonomy 关键词把包装/家居/化纤/汽车内饰押进大消费；激光/工控押进消费电子；
铝压铸滞留在机器人；色选设备押进消费电子光学。

用法：
    python stock_hunter/cleanup_tier2_20261206.py            # dry-run
    python stock_hunter/cleanup_tier2_20261206.py --apply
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
MARK = "tier2_cleanup_20261206"

# (code, 源板块, 源三级关键字, 目标板块, 目标三级, 理由)
MOVES = [
    ("002752", "大消费", "服装IP", "轻工制造", "造纸包装-包装印刷", "昇兴股份：金属包装（原关键词误挂服装IP）"),
    ("300640", "大消费", "文化用品", "轻工制造", "家居家具-家居", "德艺文创：文创家居"),
    ("603848", "大消费", "家电", "轻工制造", "家居家具-家居", "好太太：智能晾衣/家居"),
    ("605155", "大消费", "服装", "轻工制造", "家居家具-家居", "西大门：遮阳窗饰"),
    ("001335", "大消费", "批发与供应链", "化工", "涂料与电子化学品-涂料与颜料", "信凯科技：有机颜料"),
    ("300163", "大消费", "服装", "化工", "高分子材料-塑料与橡胶", "先锋新材：高分子遮阳材料"),
    ("600784", "大消费", "食品其他", "化工", "精细化工-磷化工与无机盐", "鲁银投资：盐业/无机盐"),
    ("601113", "大消费", "百货零售", "化工", "高分子材料-化学纤维", "华鼎股份：锦纶"),
    ("603073", "大消费", "服装", "化工", "高分子材料-化学纤维", "彩蝶实业：涤纶面料"),
    ("002516", "大消费", "服装", "汽车", "车身与内外饰-内外饰件", "旷达科技：汽车内饰面料"),
    ("600626", "大消费", "服装", "汽车", "车身与内外饰-内外饰件", "申达股份：汽车内饰"),
    ("300220", "消费电子", "其他电子元件", "机器人", "智能装备与机床-自动化", "金运激光：激光设备"),
    ("300227", "消费电子", "其他电子元件", "机器人", "智能装备与机床-自动化", "光韵达：激光加工"),
    ("603025", "消费电子", "其他电子元件", "机器人", "智能装备与机床-自动化", "大豪科技：缝制设备电控"),
    ("603435", "消费电子", "其他电子元件", "化工", "涂料与电子化学品-电子化学品", "嘉德利：电子胶粘材料"),
    ("688683", "消费电子", "其他电子元件", "化工", "涂料与电子化学品-电子化学品", "莱尔科技：电子薄膜/胶带"),
    ("002690", "消费电子", "光学元件与镜头", "通用机械", "基础件与工具-精密件与仪器", "美亚光电：色选/检测设备"),
    ("605133", "机器人", "本体与整机", "汽车", "车轮轮胎与压铸-轮毂与压铸", "嵘泰股份：铝压铸"),
]


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot_of(rec, board, kw):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board and kw in str(rec.get(f"concept{i}") or ""):
            return i
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    bad = [l3 for *_, l3, _ in MOVES if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{sorted(set(bad))[:5]}")
    audit = []
    for code, src, kw, board, l3, why in MOVES:
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        idx = _slot_of(rec, src, kw)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {src}/{kw}，跳过")
            continue
        l2 = l3.split("-")[0]
        rec.pop(f"category{idx}", None)
        rec.pop(f"concept{idx}", None)
        tidx = next((i for i in range(1, 10) if rec.get(f"category{i}") == board), None)
        if tidx is not None:
            tcons = _split(rec.get(f"concept{tidx}"))
            for x in (l2, l3):
                if x not in tcons:
                    tcons.append(x)
            rec[f"concept{tidx}"] = "|".join(tcons)
        else:
            free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
            rec[f"category{free}"] = board
            rec[f"concept{free}"] = f"{l2}|{l3}"
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            d.setdefault(piece, descs.get(piece, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = f"{why}（2026-12-06 串板归位）"
        rec[MARK] = {"at": now, "from": f"{src}/{kw}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": f"{src}/{kw}",
                      "to": f"{board}/{l3}", "why": why})
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_tier2_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "tier2_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
