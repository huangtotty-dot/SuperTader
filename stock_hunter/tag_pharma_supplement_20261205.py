# -*- coding: utf-8 -*-
"""医药板块全A搜索补充（2026-12-05）。

背景：owner 发现「医药板块的个股相对还是很少」。用东财 F10 的医药生物行业板块
（18 个：化学制药/中药/生物制品/原料药/医疗器械/设备/耗材/医疗服务/医院/
医药商业/流通/线下药店/医疗研发外包/医美）成分并集 = 517 只，与本池对比：

  · 已有医药成分 232 只（其中只有 57 只带 5 组结构化标签，其余是 legacy 单标签）；
  · 缺 270 只（含迈瑞/爱尔/药明康德/凯莱英/智飞等），本次补入；
  · 另有 173 只 legacy 单标签成员，同步把标签下沉进 5 组二级/三级体系（不改主板块）。

规则（沿用「只增不改」）：
  · 有编号槽位的票：追加新槽，cats[0] 不动；
  · 无编号槽位、legacy 已有板块的票：legacy 下沉到槽1，医药槽追加到槽2；
  · 无任何板块的票：医药槽写槽1（它们原来不进球池）；
  · 唯一例外 300485 赛升药业：legacy「大农业/牛」是错误标签（主营医药制造），
    主板块改为医药，审计里单列。

用法：
    python stock_hunter/tag_pharma_supplement_20261205.py            # dry-run
    python stock_hunter/tag_pharma_supplement_20261205.py --apply
"""
import argparse
import json
import os
import shutil
import sys
import time
from collections import Counter, OrderedDict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
EM = ROOT / "t_io" / "validation" / "pharma" / "em_boards_20261205.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"
PHARMA_CATS = {"医药", "中药", "创新药"}

# ---- 5 组二级 / 三级 taxonomy（与 2026-12-04 概念标签质量优化一致） ----
L_INNO = "创新药与生物制药"
L_CN = "CXO与生命科学上游"
L_DEV = "医疗器械与诊断"
L_SVC = "医药商业与服务"
L_TCM = "中药"

DESCS = {
    L_TCM: "中药板块：品牌中药、中药制剂、中药材种植与民族药。",
    f"{L_TCM}-中药制剂": "中成药、中药饮片与中药制剂生产。",
    f"{L_TCM}-品牌中药": "中华老字号与品牌中药企业。",
    f"{L_TCM}-中药材种植": "中药材种植与原料基地。",
    f"{L_TCM}-老字号": "中华老字号中药品牌。",
    f"{L_TCM}-民族药": "藏药、蒙药等民族药。",
    L_INNO: "创新药与生物制药：化学药、原料药、生物药与疫苗。",
    f"{L_INNO}-化学制药": "化学合成药、仿制药与化学创新药制造。",
    f"{L_INNO}-原料药": "化学原料药与医药中间体生产（含维生素、抗生素中间体）。",
    f"{L_INNO}-创新药": "创新药研发与商业化。",
    f"{L_INNO}-生物药": "抗体、重组蛋白、血液制品、疫苗等生物制品。",
    f"{L_INNO}-疫苗": "疫苗研发生产。",
    f"{L_INNO}-mRNA递送": "mRNA 药物与递送系统。",
    L_CN: "CXO与生命科学上游：研发/生产外包与科研试剂耗材。",
    f"{L_CN}-CRO/CDMO": "医药研发外包(CRO)与生产外包(CDMO)。",
    f"{L_CN}-临床CRO": "临床试验外包服务。",
    f"{L_CN}-临床前CRO": "药物发现与临床前研究外包。",
    f"{L_CN}-CDMO": "合同研发生产(CDMO)。",
    f"{L_CN}-生命科学上游": "科研试剂、耗材与生物试剂原料。",
    f"{L_CN}-药用包材": "药用包装材料与给药装置。",
    f"{L_CN}-模式动物": "实验动物模型与药效评价。",
    L_DEV: "医疗器械与诊断：设备、耗材与体外诊断。",
    f"{L_DEV}-医疗器械": "医用器械、耗材与诊断设备制造。",
    f"{L_DEV}-医疗设备": "影像、监护、手术、检验等医疗设备与仪器。",
    f"{L_DEV}-医疗耗材": "一次性医用耗材、骨科/介入/眼科等高值耗材及医美耗材。",
    f"{L_DEV}-诊断试剂": "体外诊断试剂与基因测序。",
    f"{L_DEV}-智慧医疗": "医疗信息化、AI 辅助诊断与医疗 IT 服务。",
    L_SVC: "医药商业与服务：流通、连锁药房与医疗服务。",
    f"{L_SVC}-医药流通": "药品与器械批发、分销与供应链服务。",
    f"{L_SVC}-连锁药房": "零售连锁药店。",
    f"{L_SVC}-医疗服务": "医院、眼科/口腔/体检等医疗服务机构。",
}

# legacy 单标签 → 结构化标签（仅用于未进东财行业并集的 6 只老成员）
def _pair(grp, third):
    # 板块 category 只有 医药/中药（中药会被 loader 合并成医药）；grp 是二级名
    return ("中药" if grp == L_TCM else "医药"), f"{grp}|{grp}-{third}"


LEGACY_MAP = {
    "化学制药": _pair(L_INNO, "化学制药"),
    "创新药": _pair(L_INNO, "创新药"),
    "生物医药": _pair(L_INNO, "生物药"),
    "肿瘤疫苗": _pair(L_INNO, "疫苗"),
    "mRNA技术平台": _pair(L_INNO, "生物药"),
    "mRNA递送系统": _pair(L_INNO, "mRNA递送"),
    "CDMO": _pair(L_CN, "CDMO"),
    "临床CRO": _pair(L_CN, "临床CRO"),
    "临床前CRO": _pair(L_CN, "临床前CRO"),
    "生命科学上游": _pair(L_CN, "生命科学上游"),
    "原料/试剂": _pair(L_CN, "生命科学上游"),
    "药用包材": _pair(L_CN, "药用包材"),
    "模式动物": _pair(L_CN, "模式动物"),
    "医疗器械": _pair(L_DEV, "医疗器械"),
    "体外诊断": _pair(L_DEV, "诊断试剂"),
    "基因测序": _pair(L_DEV, "诊断试剂"),
    "AI医疗": _pair(L_DEV, "智慧医疗"),
    "医疗服务": _pair(L_SVC, "医疗服务"),
    "医药商业": _pair(L_SVC, "医药流通"),
    "中药品牌": _pair(L_TCM, "品牌中药"),
    "种植": _pair(L_TCM, "中药材种植"),
    "百年老字号": _pair(L_TCM, "老字号"),
    "民族药": _pair(L_TCM, "民族药"),
    "中药": _pair(L_TCM, "中药制剂"),
}
# legacy 中药细分优先级（东财只分中药，保留 owner 的三级细分）
TCM_THIRD = {"中药品牌": "品牌中药", "种植": "中药材种植",
             "百年老字号": "老字号", "民族药": "民族药", "中药": "中药制剂"}
TCM_NUANCE = set(TCM_THIRD)
STATUS_LABELS = {"已上市", "未上市"}


def classify_em(boards):
    """东财行业板块 → (category, 二级|三级)。优先级：中药 > CXO > 原料药 > 化药 > 生物制品 > 器械 > 服务/商业。"""
    b = set(boards)
    if b & {"中药Ⅱ", "中药Ⅲ"}:
        return L_TCM, f"{L_TCM}|{L_TCM}-中药制剂"
    if "医疗研发外包" in b:
        return "医药", f"{L_CN}|{L_CN}-CRO/CDMO"
    if "原料药" in b:
        return "医药", f"{L_INNO}|{L_INNO}-原料药"
    if "化学制药" in b:
        return "医药", f"{L_INNO}|{L_INNO}-化学制药"
    if b & {"生物制品", "其他生物制品"}:
        return "医药", f"{L_INNO}|{L_INNO}-生物药"
    if "医疗设备" in b:
        return "医药", f"{L_DEV}|{L_DEV}-医疗设备"
    if b & {"医疗耗材", "医美耗材"}:
        return "医药", f"{L_DEV}|{L_DEV}-医疗耗材"
    if "医疗器械" in b:
        return "医药", f"{L_DEV}|{L_DEV}-医疗器械"
    if "线下药店" in b:
        return "医药", f"{L_SVC}|{L_SVC}-连锁药房"
    if b & {"医药流通", "医药商业"}:
        return "医药", f"{L_SVC}|{L_SVC}-医药流通"
    if b & {"医院", "医疗服务", "医美服务", "医疗美容"}:
        return "医药", f"{L_SVC}|{L_SVC}-医疗服务"
    return None


def next_slot(rec):
    used = [i for i in range(1, 10) if str(rec.get(f"category{i}") or "").strip()]
    return max(used) + 1 if used else 1


def toks(v):
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split("|") if x.strip()]


def is_pharma_member(rec):
    for i in range(1, 10):
        if str(rec.get(f"category{i}") or "").strip() in PHARMA_CATS:
            return True
    if not any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10)):
        if str(rec.get("category") or "").strip() in PHARMA_CATS:
            return True
    return False


def build_plan(data, em_union):
    plan = OrderedDict()  # code -> dict(action, cat, concept, note)
    for code, rec in data.items():
        if not isinstance(rec, dict):
            continue
        name = str(rec.get("name") or "")
        em = em_union.get(code)
        member = is_pharma_member(rec)
        if not member:
            if not em:
                continue
            if "ST" in name:
                continue
            got = classify_em(em)
            if not got:
                continue
            action = "add"
            cat, concept = got
            plan[code] = {"action": action, "cat": cat, "concept": concept,
                          "boards": em, "name": name}
        else:
            # legacy 单标签成员 → 结构化（有编号槽位的 57 只不动）
            if any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10)):
                continue
            legacy_cat = str(rec.get("category") or "").strip()
            legacy_con = str(rec.get("concept") or "").strip()
            if legacy_cat not in PHARMA_CATS:
                continue
            got = None
            legacy_pair = LEGACY_MAP.get(legacy_con)
            if em:
                got = classify_em(em)
                if got and got[1].split("|")[0] == L_TCM and legacy_con in TCM_NUANCE:
                    # 东财只分中药；保留 owner 的三级细分（品牌/种植/老字号/民族药）
                    got = (L_TCM, f"{L_TCM}|{L_TCM}-{TCM_THIRD[legacy_con]}")
                elif got and legacy_pair and \
                        legacy_pair[1].split("|")[0] == got[1].split("|")[0]:
                    # 东财与旧标签同一二级 → 保留旧的三级细分（体外诊断/疫苗/创新药…）
                    got = legacy_pair
            elif legacy_pair:
                got = legacy_pair
            if not got:
                continue
            plan[code] = {"action": "relabel", "cat": got[0], "concept": got[1],
                          "boards": em or [legacy_con], "name": name}
    return plan


def apply_plan(data, plan, dry=True):
    changed = []
    audit = []
    for code, p in plan.items():
        rec = data[code]
        numbered = any(str(rec.get(f"category{i}") or "").strip() for i in range(1, 10))
        legacy_cat = str(rec.get("category") or "").strip()
        legacy_con = str(rec.get("concept") or "").strip()
        slot = next_slot(rec)
        moved_primary = False
        if not numbered and legacy_cat and legacy_cat not in PHARMA_CATS:
            if code == "300485":  # legacy「大农业/牛」错标 ⇒ 医药直接占槽1
                slot = 1
                moved_primary = True
            else:  # legacy 下沉槽1，医药追加槽2
                rec["category1"], rec["concept1"] = legacy_cat, legacy_con
                slot = 2
        if slot > 9:
            raise RuntimeError(f"{code} 槽位已满")
        cat, concept = p["cat"], p["concept"]
        rec[f"category{slot}"] = cat
        rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in [x for x in concept.split("|") if x.strip()]:
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"pharma_supplement_{DATE}"] = p["action"]
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        changed.append(code)
        audit.append({"code": code, "name": p["name"], "action": p["action"],
                      "slot": slot, "category": cat, "concept": concept,
                      "boards": p["boards"], "legacy": f"{legacy_cat}/{legacy_con}",
                      "moved_primary": moved_primary})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"pharma_supplement_backup_{DATE}_{time.strftime('%H%M%S')}.json"
        shutil.copy2(WL, bak)
        tmp = WL.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, WL)
        print(f"[backup] {bak}")
    return changed, audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    data = json.loads(WL.read_text(encoding="utf-8"))
    em = json.loads(EM.read_text(encoding="utf-8"))
    em_union = {}
    for board, rows in em.items():
        for r in rows:
            em_union.setdefault(r["code"], [])
            if board not in em_union[r["code"]]:
                em_union[r["code"]].append(board)

    plan = build_plan(data, em_union)
    by_action = Counter(p["action"] for p in plan.values())
    by_label = Counter(p["concept"] for p in plan.values())
    print(f"计划变更 {len(plan)} 只：{dict(by_action)}")
    print("按标签：")
    for label, n in by_label.most_common():
        print(f"  {n:4d}  {label}")
    # 槽位/主板块影响
    prim_changes = []
    for code, p in plan.items():
        rec = data[code]
        before = next((str(rec.get(f"category{i}") or "").strip() for i in range(1, 10)
                       if str(rec.get(f"category{i}") or "").strip()), "")
        if not before:
            before = str(rec.get("category") or "").split("|")[0].strip()
        if p["action"] == "relabel" or code == "300485":
            after = p["cat"] if code == "300485" else before
        else:
            after = before or p["cat"]
        if after != before:
            prim_changes.append((code, p["name"], before, after))
    print(f"主板块变化 {len(prim_changes)} 只：{prim_changes[:5]}")

    changed, audit = apply_plan(data, plan, dry=not args.apply)
    out = ROOT / "t_io" / "validation" / "pharma" / f"pharma_supplement_audit_{DATE}.json"
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out}  ({len(changed)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
