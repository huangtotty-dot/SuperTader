# -*- coding: utf-8 -*-
"""有色金属新增二级「金属新材料」+ 同花顺成员整合（2026-12-08，owner）。

owner：「选股猎手中的有色金属 根据图片中的内容继续整合金属新材料」。
图片 = 同花顺「金属新材料」板块（34 只）。同花顺的行业树是
**有色金属 → 贵金属 / 工业金属 / 小金属 / 金属新材料**，我们原先把新材料和
钢铁、贸易一起塞进兜底的「其他材料与配套」，二级不可比。本次按同花顺口径
**新建二级「金属新材料」**（有色金属第 5 个二级），把成分收进来：

  磁性材料            <- 稀有金属-稀土里的钕铁硼/永磁（同花顺也归新材料）
  高温合金与特种合金    <- 军工/商业航天/核聚变里的高温合金、耐蚀合金
  粉末冶金与金属粉体    <- 金属粉体、硬质合金、金属基复合材料
  铜铝加工材          <- 铜/铝板带箔、铜合金、晶粒细化剂
  电子与功能材料       <- 非晶纳米晶、金属软磁粉芯、电接触/钎焊材料

**只增不改**（铁律）：已有其他主板块的票（军工/商业航天/可控核聚变/电池/
环保与公用/液冷/电力）只**追加**一个有色金属槽位，主板块与 OSC 归属不动。

另附一处纠错：600872 中炬高新（厨邦酱油）原本唯一标签是
「有色金属-其他材料与配套-金属新材料」，属明显误挂，改归 大消费-食品饮料-调味品。

成分来源：owner 提供的同花顺「金属新材料」截图（33 只可辨认，板块头标 34 只，
缺的 1 只截图未覆盖，非成分未收录；另有 3 只仓库内已是「金属新材料」但不在
该截图内的票一并迁入新二级，保持 L3 不悬空）。

用法：
    python stock_hunter/tag_metal_new_materials_20261208.py           # dry-run
    python stock_hunter/tag_metal_new_materials_20261208.py --apply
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
BOARD = "有色金属"
CAT = "金属新材料"
MARK = "metal_new_materials_20261208"

L3_MAG = "金属新材料-磁性材料"
L3_ALLOY = "金属新材料-高温合金与特种合金"
L3_POWDER = "金属新材料-粉末冶金与金属粉体"
L3_STRIP = "金属新材料-铜铝加工材"
L3_FUNC = "金属新材料-电子与功能材料"

DESCS = {
    CAT: "以金属材料本身的功能/结构性能为核心的新材料：磁性材料、高温合金、"
         "粉末冶金与金属粉体、铜铝加工材、电子与功能材料（同花顺「有色金属-金属新材料」口径）。",
    L3_MAG: "钕铁硼永磁与铁氧体、软磁等磁性材料，用于电机、风电、新能源车与消费电子。",
    L3_ALLOY: "高温合金、耐蚀合金、特种不锈钢与金属间化合物，面向航空发动机、燃气轮机、"
              "核电与化工装备。",
    L3_POWDER: "金属粉体（铜/铁/银/铝粉）、硬质合金、粉末冶金制品与金属基复合材料。",
    L3_STRIP: "铜/铝板带箔、铜管铜棒、铜合金导体与晶粒细化剂等加工材（不含铜铝矿采选冶炼）。",
    L3_FUNC: "非晶/纳米晶合金、金属软磁粉芯（PFC 用）、电接触与钎焊材料等电子功能金属材料。",
}

# code: (name, L3, 说明)
TARGETS = {
    # ── 磁性材料 ────────────────────────────────────────────────
    "000795": ("英洛华", L3_MAG, "钕铁硼永磁与电机，稀土磁材一体。"),
    "000970": ("中科三环", L3_MAG, "钕铁硼永磁材料龙头。"),
    "300127": ("银河磁体", L3_MAG, "粘结钕铁硼与热压磁体。"),
    "300748": ("金力永磁", L3_MAG, "高性能钕铁硼永磁，新能源车/风电主供。"),
    "300835": ("龙磁科技", L3_MAG, "铁氧体永磁与钕铁硼。"),
    "301141": ("中科磁业", L3_MAG, "永磁铁氧体与钕铁硼磁体。"),
    "301323": ("新莱福", L3_MAG, "柔性永磁/吸附功能材料（磁胶、磁性白板）。"),
    "301622": ("英思特", L3_MAG, "稀土永磁器件（消费电子磁组件）。"),
    "600366": ("宁波韵升", L3_MAG, "钕铁硼永磁与伺服电机。"),
    "603072": ("天和磁材", L3_MAG, "高性能钕铁硼永磁。"),
    "688077": ("大地熊", L3_MAG, "烧结钕铁硼永磁。"),
    # ── 高温合金与特种合金 ──────────────────────────────────────
    "000633": ("合金投资", L3_ALLOY, "镍基耐蚀/电真空合金材料。"),
    "000969": ("安泰科技", L3_ALLOY, "难熔钨钼、精密合金与金属材料（核聚变第一壁配套）。"),
    "300855": ("图南股份", L3_ALLOY, "高温合金（变形/铸造）与耐蚀合金。"),
    "300963": ("中洲特材", L3_ALLOY, "镍钴基高温耐蚀合金。"),
    "301522": ("上大股份", L3_ALLOY, "高温合金返回料再生与变形高温合金。"),
    "688102": ("斯瑞新材", L3_ALLOY, "铜合金与特种金属材料（高压开关/光模块结构件）。"),
    "920576": ("天力复合", L3_ALLOY, "层状金属复合材料（钛钢/镍钢）。"),
    # ── 粉末冶金与金属粉体 ──────────────────────────────────────
    "301531": ("春光集团", L3_POWDER, "金属粉体与粉末冶金制品。"),
    "300930": ("屹通新材", L3_POWDER, "金属粉体（铜粉/铁粉）与再生金属，兼资源再生。"),
    "688456": ("有研粉材", L3_POWDER, "有色金属粉体材料（铜/银/微电子焊粉）。"),
    "688786": ("悦安新材", L3_POWDER, "羰基铁粉与软磁/吸波金属粉体。"),
    "688811": ("有研复材", L3_POWDER, "金属基复合材料（硅铝/铝基）与双金属层状材料。"),
    "920078": ("族兴新材", L3_POWDER, "铝基颜料与金属粉体（铝粉/铝浆）。"),
    "920751": ("惠同新材", L3_POWDER, "金属纤维与金属纤维毡（铁铬铝纤维）。"),
    # ── 铜铝加工材 ──────────────────────────────────────────────
    "600255": ("鑫科材料", L3_STRIP, "铜及铜合金板带、高精度铜带。"),
    "601137": ("博威合金", L3_STRIP, "铜合金棒线/板带与精密铜合金（兼液冷模组）。"),
    "603124": ("江南新材", L3_STRIP, "铜球与铜基电子材料（PCB 电镀用）。"),
    "603978": ("深圳新星", L3_STRIP, "铝晶粒细化剂与铝加工辅料。"),
    "605158": ("华达新材", L3_STRIP, "铝板带箔与彩涂板。"),
    # ── 电子与功能材料 ──────────────────────────────────────────
    "300811": ("铂科新材", L3_FUNC, "金属软磁粉芯（PFC/电感用）与合金粉末。"),
    "688190": ("云路股份", L3_FUNC, "非晶合金与纳米晶带材。"),
    "920152": ("昆工科技", L3_FUNC, "冶金电极材料（铝/铜电极）与节能降碳。"),
    # 仓库内原有「其他材料与配套-金属新材料」、不在同花顺截图里的 3 只，随迁保持 L3 不悬空
    "600768": ("富邦新材", L3_FUNC, "银基电接触材料（2025 年占收入 70%）。"),
    "603045": ("福达合金", L3_FUNC, "电接触材料（银基/铜基触点）。"),
    "688379": ("华光新材", L3_FUNC, "钎焊材料（银基/铜基钎料）。"),
}

# 纠错：误挂到「金属新材料」的非金属材料票
RECLASSIFY = {
    "600872": ("中炬高新", "大消费", "食品饮料|食品饮料-调味品",
               "厨邦酱油/调味品主业，与金属材料无关，属历史误挂。"),
}

# 本次不动的（留档）
SKIPPED = {
    "300224": ("正海磁材", "钕铁硼永磁，但同花顺该板块截图未收录，且现挂稀有金属-稀土，暂不动。"),
}


def next_slot(r):
    used = [i for i in range(1, 10) if str(r.get(f"category{i}", "") or "").strip()]
    return (max(used) + 1) if used else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.load(open(WL, encoding="utf-8"))
    all_desc = {**json.load(open(DESC_FP, encoding="utf-8")), **DESCS}
    now = time.strftime("%Y-%m-%d %H:%M:%S")

    for sub in DESCS:
        if not all_desc.get(sub):
            raise SystemExit(f"新概念未登记：{sub}")

    changed, appended, moved = [], [], []
    for code, (name, l3, reason) in TARGETS.items():
        r = data.get(code)
        if not isinstance(r, dict):
            raise SystemExit(f"不在 watchlist：{code} {name}")
        if r.get("name") != name:
            raise SystemExit(f"名称不符：{code} 期望 {name}，实际 {r.get('name')}")
        con = f"{CAT}|{l3}"
        idx = next((i for i in range(1, 10)
                    if str(r.get(f"category{i}", "") or "") == BOARD), None)
        if idx is not None:
            old = str(r.get(f"concept{idx}", "") or "")
            if old == con:
                print("已打标，跳过", code, name)
                continue
            r[f"category{idx}"] = BOARD
            r[f"concept{idx}"] = con
            moved.append({"code": code, "name": name, "from": old, "to": con})
            print("改挂", code, name, f"[{old}] -> [{con}]")
        else:
            i = next_slot(r)
            if i > 9:
                raise SystemExit(f"{code} 槽位超限")
            r[f"category{i}"] = BOARD
            r[f"concept{i}"] = con
            appended.append({"code": code, "name": name, "slot": i, "to": con})
            print("追加槽位", code, name, f"category{i}={BOARD} concept{i}={con}")
        r.setdefault("concept_reason", {})[l3] = f"{name}：{reason}"
        r.setdefault("concept_desc", {}).setdefault(l3, DESCS[l3])
        r["concept_desc"].setdefault(CAT, DESCS[CAT])
        r[MARK] = {"at": now, "l2": CAT, "l3": l3}
        r["updated_at"] = now
        changed.append({"code": code, "name": name, "l3": l3})

    for code, (name, cat, con, reason) in RECLASSIFY.items():
        r = data.get(code)
        if not isinstance(r, dict):
            raise SystemExit(f"不在 watchlist：{code} {name}")
        if r.get("name") != name:
            raise SystemExit(f"名称不符：{code} 期望 {name}，实际 {r.get('name')}")
        idx = next((i for i in range(1, 10)
                    if str(r.get(f"category{i}", "") or "") == BOARD), None)
        if idx is None:
            print("已纠错，跳过", code, name)
            continue
        old = str(r.get(f"concept{idx}", "") or "")
        r[f"category{idx}"] = cat
        r[f"concept{idx}"] = con
        r.setdefault("concept_reason", {})[con.split("-")[-1]] = f"{name}：{reason}"
        r[MARK + "_reclass"] = {"at": now, "from": f"{BOARD}/{old}", "to": f"{cat}/{con}"}
        r["updated_at"] = now
        moved.append({"code": code, "name": name, "from": old, "to": con})
        print("纠错改归", code, name, f"[{old}] -> [{cat}/{con}]")

    print(f"\n共 {len(changed)} 只归入「{CAT}」：改挂 {len(moved) - len(RECLASSIFY)}、"
          f"追加槽位 {len(appended)}；纠错 {len(RECLASSIFY)} 只；暂不动 {len(SKIPPED)} 只")
    for c, (n, why) in SKIPPED.items():
        print("  暂不动", c, n, why)
    if not args.apply:
        print("（dry-run，未写盘）")
        return

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_metal_new_materials_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    tmp.replace(WL)

    descs = json.load(open(DESC_FP, encoding="utf-8"))
    descs.update(DESCS)
    with open(DESC_FP, "w", encoding="utf-8") as f:
        json.dump(descs, f, ensure_ascii=False, indent=1)

    fp = OUT_DIR / "metal_new_materials_20261208.json"
    with open(fp, "w", encoding="utf-8") as f:
        json.dump({"at": now,
                   "source": "owner 提供的同花顺「金属新材料」板块截图（33 只可辨认，头标 34 只）",
                   "targets": changed, "moved": moved, "appended": appended,
                   "reclassified": [{"code": c, "name": v[0], "to": f"{v[1]}/{v[2]}",
                                     "reason": v[3]} for c, v in RECLASSIFY.items()],
                   "skipped": [{"code": c, "name": n, "why": w} for c, (n, w) in SKIPPED.items()],
                   "backup": str(bak)}, f, ensure_ascii=False, indent=1)
    print(f"备份 {bak}\n审计 {fp}")


if __name__ == "__main__":
    main()
