# -*- coding: utf-8 -*-
"""物理AI 成分股纯正性修正（2026-12-13 owner 要求仔细排查）。

排查 73 只，发现 11 只明显错归（主业与物理AI标签不符）：

  · 有正确归属、只去物理AI标签（6 只）：
      002278 神开股份 石油钻采 → 去掉具身本体
      603657 春光科技 清洁电器软管 → 去掉具身本体（留大消费家电零部件）
      002009 天奇股份 汽车物流装备 → 去掉数据采集（留机器人）
      002076 星光股份 LED → 去掉数据采集（留电池）
      002354 天娱数科 数字营销 → 去掉数据采集（留AI应用）
      603466 风语筑 数字展示 → 去掉数据采集（留AI应用）
  · 无归属、改派主板块（5 只）：
      001229 魅视科技 显控/坐席协作 → 消费电子/消费电子终端
      300622 博士眼镜 眼镜零售 → 大消费/百货与连锁
      603528 多伦科技 驾考/车检 → AI应用/AI企业服务
      603901 永创智能 包装机械 → 通用机械/重型与搬运装备
      600480 凌云股份 汽车管路 → 汽车/车身与内外饰

用法：
    python stock_hunter/tag_physicalai_fix_mislabel_20261213.py            # dry-run
    python stock_hunter/tag_physicalai_fix_mislabel_20261213.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261213"

# 只去掉物理AI标签（保留其它槽）
DROP = ["002278", "603657", "002009", "002076", "002354", "603466"]

# 改派主板块（物理AI槽 → 新板块）
REHOME = {
    "001229": ("消费电子", "消费电子终端|消费电子终端-智能终端与模组"),  # 魅视:显控/坐席协作
    "300622": ("大消费", "百货与连锁|百货与连锁-专业连锁"),          # 博士眼镜:眼镜零售
    "603528": ("AI应用", "AI企业服务|AI企业服务-智慧城市"),        # 多伦:驾考/智慧交通
    "603901": ("通用机械", "重型与搬运装备|重型与搬运装备-印刷包装机械"),  # 永创:包装机械
    "600480": ("汽车", "发动机与热管理|发动机与热管理-热管理与管路"),   # 凌云:汽车管路
}


def phys_slots(rec):
    return [i for i in range(1, 10) if str(rec.get(f"category{i}") or "") == "物理AI"]


def compress_slots(rec):
    """清空后压缩空槽（把后面的槽上移）。"""
    pairs = []
    for i in range(1, 10):
        cat = str(rec.get(f"category{i}") or "").strip()
        if cat:
            pairs.append((cat, rec.get(f"concept{i}") or ""))
    for i in range(1, 10):
        rec.pop(f"category{i}", None)
        rec.pop(f"concept{i}", None)
    for n, (cat, con) in enumerate(pairs, 1):
        rec[f"category{n}"] = cat
        rec[f"concept{n}"] = con


def apply_fix(data, dry=True):
    audit = []
    for code in DROP:
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = phys_slots(rec)
        if not slots:
            continue
        for s in slots:
            rec[f"category{s}"] = ""
            rec[f"concept{s}"] = ""
        compress_slots(rec)
        rec[f"physicalai_fix_{DATE}"] = "drop"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append((code, rec.get("name"), "drop"))
    for code, (new_cat, new_con) in REHOME.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = phys_slots(rec)
        if not slots:
            raise RuntimeError(f"{code} 无物理AI槽")
        s = slots[0]
        rec[f"category{s}"] = new_cat
        rec[f"concept{s}"] = new_con
        rec[f"physicalai_fix_{DATE}"] = f"rehome:{new_cat}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append((code, rec.get("name"), f"rehome→{new_cat}"))
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"physicalai_fix_{DATE}_{time.strftime('%H%M%S')}.json"
        shutil.copy2(WL, bak)
        tmp = WL.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, WL)
        print(f"[backup] {bak}")
    return audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    audit = apply_fix(data, dry=not args.apply)
    for code, name, kind in audit:
        print(f"  {code} {name}: {kind}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
