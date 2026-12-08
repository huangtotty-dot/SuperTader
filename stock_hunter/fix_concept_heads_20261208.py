# -*- coding: utf-8 -*-
"""把「二级名解析不出来」的 concept 补齐（2026-12-08）。

背景：`WatchlistLoader` / `load_concept_summary` 一律用 `concept.split("|")[0]` 当**二级**。
凡是真的二级名不在 `HIER_L2[板块]` 里的槽位，都会变成「孤票」——
星轨图「二级贡献度」看不到它，猎手板块明细的二级股票数也偏少。

本次全表扫描发现两处（外加一条刻意的例外）：

  A. 通用机械 98 只：只写了三级、没写二级前缀
       "重型与搬运装备-工程机械"  →  "重型与搬运装备|重型与搬运装备-工程机械"
     这一批直接把 `tests/phase3/test_unclassified_fill_20261205.py::test_04`
     （通用机械二级数=5）顶成长期失败。

  B. 机器人 3 只 / 化工 3 只：二级名写错（不是缺前缀）
       "核心零部件|核心零部件-传动"              → "核心零部件-传动"
       "核心零部件|核心零部件-传动-减速器"        → "核心零部件-传动|核心零部件-传动-减速器"
       "涂料与电子化学品-涂料与颜料"              → "涂料与电子化学品|涂料与电子化学品-涂料与颜料"

  C. 刻意例外：300758 七彩化学的 `PCB股权与产业投资`（见 fix_300758_pcb_20261206.py：
     参股口径、不是产品二级）——**不动**，测试里显式白名单。

只改 concept 字符串，不动一级板块、不动评分字段；已有合法二级的跳过（幂等）。

用法：
    python stock_hunter/fix_concept_heads_20261208.py            # dry-run
    python stock_hunter/fix_concept_heads_20261208.py --apply
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "backup"
OUT_DIR = ROOT / "t_io" / "validation" / "unclassified"
MARK = "concept_head_fix_20261208"
HEAVY = "通用机械"

# A. 通用机械：三级的 L2 归属（目前全部落在「重型与搬运装备」下）
L3_TO_L2 = {
    "重型与搬运装备-工程机械": "重型与搬运装备",
    "重型与搬运装备-其他专用装备": "重型与搬运装备",
    "重型与搬运装备-印刷包装机械": "重型与搬运装备",
    "重型与搬运装备-纺织机械": "重型与搬运装备",
    "重型与搬运装备-能源与矿山装备": "重型与搬运装备",
}

# B. 二级名写错的个别票：code -> (名称, 板块, 旧 concept, 新 concept)
EXPLICIT = {
    "002126": ("银轮股份", "机器人", "核心零部件|核心零部件-传动",
               "核心零部件-传动"),
    "002765": ("蓝黛科技", "机器人", "核心零部件|核心零部件-传动-减速器",
               "核心零部件-传动|核心零部件-传动-减速器"),
    "300885": ("海昌新材", "机器人", "核心零部件|核心零部件-传动-轴承",
               "核心零部件-传动|核心零部件-传动-轴承"),
    "300637": ("扬帆新材", "化工", "涂料与电子化学品-涂料与颜料",
               "涂料与电子化学品|涂料与电子化学品-涂料与颜料"),
    "300665": ("飞鹿股份", "化工", "涂料与电子化学品-涂料与颜料",
               "涂料与电子化学品|涂料与电子化学品-涂料与颜料"),
    "301209": ("联合化学", "化工", "涂料与电子化学品-涂料与颜料",
               "涂料与电子化学品|涂料与电子化学品-涂料与颜料"),
}

# C. 刻意例外（不改，测试白名单）
EXEMPT = {"300758": "PCB股权与产业投资（参股口径，非产品二级）"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    import gui

    l2s = gui.HIER_L2[HEAVY]
    for l3, l2 in L3_TO_L2.items():
        if l2 not in l2s:
            raise SystemExit(f"L2 不在 HIER_L2[{HEAVY}]：{l2}")

    data = json.load(open(WL, encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    changed = []

    # ── A. 通用机械：补二级前缀 ──
    for code, r in data.items():
        if not isinstance(r, dict):
            continue
        for k in range(1, 10):
            if str(r.get(f"category{k}") or "") != HEAVY:
                continue
            con = str(r.get(f"concept{k}") or "")
            if con.split("|")[0].strip() in l2s:
                continue                       # 已合法（幂等）
            l2 = L3_TO_L2.get(con)
            if not l2:
                print(f"⚠ {code} {r.get('name')} 三级未登记归属，跳过：{con}")
                continue
            changed.append({"code": code, "name": r.get("name"), "slot": k,
                            "board": HEAVY, "from": con, "to": f"{l2}|{con}"})
            r[f"concept{k}"] = f"{l2}|{con}"
            r[MARK] = {"at": now, "from": con, "to": r[f"concept{k}"]}
            r["updated_at"] = now

    # ── B. 二级名写错的个别票 ──
    for code, (name, board, old, new) in EXPLICIT.items():
        r = data.get(code)
        if not isinstance(r, dict):
            raise SystemExit(f"不在 watchlist：{code} {name}")
        if r.get("name") != name:
            raise SystemExit(f"名称不符：{code} 期望 {name}，实际 {r.get('name')}")
        if board not in gui.HIER_L2:
            raise SystemExit(f"板块未登记：{board}")
        if new.split("|")[0].strip() not in gui.HIER_L2[board]:
            raise SystemExit(f"目标二级不在 HIER_L2[{board}]：{new}")
        done = False
        for k in range(1, 10):
            if str(r.get(f"category{k}") or "") != board:
                continue
            con = str(r.get(f"concept{k}") or "")
            if con == new:
                done = True
                break
            if con != old:
                continue                       # 别的写法，不动
            r[f"concept{k}"] = new
            r[MARK] = {"at": now, "from": con, "to": new}
            r["updated_at"] = now
            changed.append({"code": code, "name": name, "slot": k,
                            "board": board, "from": con, "to": new})
            done = True
            break
        if not done:
            print(f"⚠ {code} {name} 未找到旧 concept「{old}」，跳过（可能已修或又改过）")

    # 补前缀/改写法会改 concept 字符串 ⇒ 同步「归位留痕」里的同名值，
    # 否则 `test_unclassified_fill_20261205::test_01` 的等式会失配。
    marks_synced = []
    for code, r in data.items():
        if not isinstance(r, dict):
            continue
        cons = {str(r.get(f"concept{k}") or "") for k in range(1, 10)}
        v = r.get("unclassified_fill_20261205")
        if not isinstance(v, str) or v in cons:
            continue
        hit = next((c for c in cons if c.endswith("|" + v) or c == v), None)
        if hit:
            r["unclassified_fill_20261205"] = hit
            marks_synced.append({"code": code, "name": r.get("name"),
                                 "from": v, "to": hit})

    print(f"待修 {len(changed)} 条；同步归位留痕 {len(marks_synced)} 条")
    for x in changed[:8]:
        print("   ", x["code"], x["name"], x["from"], "->", x["to"])
    if len(changed) > 8:
        print(f"    …其余 {len(changed) - 8} 条同类")
    print(f"刻意例外（不动）：{EXEMPT}")
    if not args.apply:
        print("（dry-run，未写盘）")
        return
    if not changed and not marks_synced:
        print("无需改动")
        return

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_concept_heads_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    tmp.replace(WL)
    fp = OUT_DIR / "concept_heads_20261208.json"
    with open(fp, "w", encoding="utf-8") as f:
        json.dump({"at": now, "changed": changed, "marks_synced": marks_synced,
                   "exempt": EXEMPT, "backup": str(bak)}, f, ensure_ascii=False, indent=1)
    print(f"备份 {bak}\n审计 {fp}")


if __name__ == "__main__":
    main()
