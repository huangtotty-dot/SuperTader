# -*- coding: utf-8 -*-
"""兑现 2026-11-29 的「移出」覆盖（2026-12-06，第七批）。

`data_cleaning/category_cleanup_lib_20261129.py` 里有 9 条「None=移出」的逐股审计
（AI应用×3、地产×1、机器人×5）。12-05 自动填充又把槽位加了回来，等于审计结论被
覆盖掉。本脚本只处理有明确替代归属的 4 只，其余（002122/300461/301599/920096/
920790/920932）证据不足者暂不动：

  · 600936 北投科技：AI应用 → 地产/设计咨询（勘察设计与试验检测）；
  · 920174 五新智能：地产 → 通用机械/重型装备（隧道施工装备）；
  · 301568 思泰克：机器人 → PCB/PCB设备-检测与测试（3D SPI/AOI）；
  · 920932 科达自控：AI应用 → 机器人/自动化（矿山自动控制系统）。

用法：
    python stock_hunter/fix_removal_overrides_20261206.py            # dry-run
    python stock_hunter/fix_removal_overrides_20261206.py --apply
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
MARK = "removal_override_20261206"

# (code, 源板块, 源三级关键字, 目标板块, 目标三级, 理由)
MOVES = [
    ("600936", "AI应用", "IT服务", "地产", "工程设计与园林-设计咨询",
     "北投科技：勘察设计/试验检测（11-29 审计移出 AI应用）"),
    ("920174", "地产", "基建施工", "通用机械", "重型与搬运装备-重型装备",
     "五新智能：隧道施工智能装备（11-29 审计移出地产）"),
    ("301568", "机器人", "自动化", "PCB", "PCB设备与化学品-检测与测试",
     "思泰克：3D SPI/AOI 检测设备（11-29 审计移出机器人）"),
    ("920932", "AI应用", "软件开发", "机器人", "智能装备与机床-自动化",
     "科达自控：矿山数据监测与自动控制（11-29 审计移出 AI应用）"),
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
        raise SystemExit(f"目标三级未登记：{bad}")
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
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = f"{why}（2026-12-06 兑现 11-29 移出覆盖）"
        rec[MARK] = {"at": now, "from": f"{src}/{kw}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": f"{src}/{kw}",
                      "to": f"{board}/{l3}", "why": why})
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_removal_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "removal_override_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
