# -*- coding: utf-8 -*-
"""云计算板块二级/三级梳理（2026-12-05）。

背景：owner「继续按这个思路整合所有板块」。云计算 41 只原来 25 个扁平标签，
多数带 `IaaS-`/`PaaS-`/`SaaS-` 前缀却不成层，猎手卡片无法按层级聚合。
本次按云服务栈重组为 **6 二级 / 17 三级**：

  云基础设施（13）: IDC与数据中心 8 / 云平台与多云管理 5
  IaaS与边缘计算（6）: IaaS计算与存储 5 / 边缘计算与CDN 1
  PaaS平台（4）: 应用开发与运维 2 / 数据与AI平台 1 / 低代码与工业底座 1
  企业SaaS（5）: 办公协同 2 / 企业资源与人力 2 / 工业与建筑 1
  行业SaaS（8）: 医疗健康 1 / 教育政企 1 / 商贸零售与营销 3 / 酒店餐饮文旅 1 /
                数字创意与GIS 2
  云通信与运营商（5）: 云通信与消息 2 / 运营商云 3

分类依据：东财 F10 行业（`tmp/cc_em_boards.json`：IT服务、软件开发、通信服务、
电信运营商）+ 原标签语义；多标签个股取**主导收入**一条，避免二层里重复计数。

规则（沿用「只增不改」）：只改**云计算槽**（category=云计算）的 concept；其它
板块槽位、主板块全部不动；无编号槽位的 legacy 成员补槽1（仍为云计算）。concept
形如 `二级|二级-三级`，并补 concept_desc。

用法：
    python stock_hunter/tag_cc_hierarchy_20261205.py            # dry-run
    python stock_hunter/tag_cc_hierarchy_20261205.py --apply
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
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "stock_hunter"))
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"
BOARD = "云计算"

L_INF = "云基础设施"
L_IAA = "IaaS与边缘计算"
L_PAA = "PaaS平台"
L_ESA = "企业SaaS"
L_ISA = "行业SaaS"
L_COM = "云通信与运营商"

GROUPS = OrderedDict([
    (L_INF, OrderedDict([
        ("IDC与数据中心", "000815,002335,002757,300052,300738,600126,600589,603881"),
        ("云平台与多云管理", "000034,000938,300454,600410,600602"),
    ])),
    (L_IAA, OrderedDict([
        ("IaaS计算与存储", "300383,300846,600666,603019,688158"),
        ("边缘计算与CDN", "300017"),
    ])),
    (L_PAA, OrderedDict([
        ("应用开发与运维", "300608,688118"),
        ("数据与AI平台", "688031"),
        ("低代码与工业底座", "300378"),
    ])),
    (L_ESA, OrderedDict([
        ("办公协同", "688111,688369"),
        ("企业资源与人力", "600588,920953"),
        ("工业与建筑", "002410"),
    ])),
    (L_ISA, OrderedDict([
        ("医疗健康", "300253"),
        ("教育政企", "300248"),
        ("商贸零售与营销", "300130,002315,920227"),
        ("酒店餐饮文旅", "002153"),
        ("数字创意与GIS", "300624,300036"),
    ])),
    (L_COM, OrderedDict([
        ("云通信与消息", "002123,002148"),
        ("运营商云", "600050,600941,601728"),
    ])),
])

DESCS = {
    L_INF: "云基础设施：数据中心与云平台底座。",
    f"{L_INF}-IDC与数据中心": "自建/运营数据中心、机柜与批发型 IDC。",
    f"{L_INF}-云平台与多云管理": "云管平台、私有云与多云运营。",
    L_IAA: "IaaS与边缘计算：公有云算力与边缘分发。",
    f"{L_IAA}-IaaS计算与存储": "公有云计算、存储与云服务转售运营。",
    f"{L_IAA}-边缘计算与CDN": "CDN、边缘节点与分发网络。",
    L_PAA: "PaaS平台：应用平台、数据平台与低代码。",
    f"{L_PAA}-应用开发与运维": "中间件、开发运维平台与应用集成。",
    f"{L_PAA}-数据与AI平台": "大数据平台、数据仓库与 AI 训练底座。",
    f"{L_PAA}-低代码与工业底座": "工业低代码与数智化底座。",
    L_ESA: "企业SaaS：办公协同与企业资源管理。",
    f"{L_ESA}-办公协同": "办公套件、协同与文档云。",
    f"{L_ESA}-企业资源与人力": "ERP、财务人力与企业管理 SaaS。",
    f"{L_ESA}-工业与建筑": "建筑工程造价与工业企业管理 SaaS。",
    L_ISA: "行业SaaS：垂直行业云服务。",
    f"{L_ISA}-医疗健康": "医院云与互联网医疗 SaaS。",
    f"{L_ISA}-教育政企": "智慧校园与政企服务 SaaS。",
    f"{L_ISA}-商贸零售与营销": "商户经营、外贸获客与电商 SaaS。",
    f"{L_ISA}-酒店餐饮文旅": "酒店餐饮与文旅信息系统。",
    f"{L_ISA}-数字创意与GIS": "创意软件、地图选址与地理信息 SaaS。",
    L_COM: "云通信与运营商：消息服务与电信云。",
    f"{L_COM}-云通信与消息": "短信、消息与云通信服务。",
    f"{L_COM}-运营商云": "三大运营商云（天翼云/移动云/联通云）。",
}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def members_from_loader():
    from modules.data_loader import WatchlistLoader, category_concept_map
    df = WatchlistLoader().load(str(WL))
    return set((category_concept_map(df).get(BOARD) or {}).keys())


def build_plan():
    plan = OrderedDict()
    for l2, m in GROUPS.items():
        for l3, codes in m.items():
            concept = f"{l2}|{l2}-{l3}"
            for c in csv_codes(codes):
                if c in plan:
                    raise RuntimeError(f"{c} 重复分配：{plan[c]} / {concept}")
                plan[c] = (l2, l3, concept)
    return plan


def board_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == BOARD]


def next_slot(rec):
    used = [i for i in range(1, 10) if str(rec.get(f"category{i}") or "").strip()]
    return max(used) + 1 if used else 1


def apply_plan(data, plan, member_set, dry=True):
    problems = [c for c in member_set if c not in plan]
    extras = [c for c in plan if c not in member_set]
    if problems or extras:
        raise RuntimeError(f"成员覆盖不符：未分配 {problems[:8]}（{len(problems)}）"
                           f"；不在板块 {extras[:8]}（{len(extras)}）")
    audit = []
    for code, (l2, l3, concept) in plan.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            raise RuntimeError(f"{code} 不在 watchlist")
        slots = board_slots(rec)
        if slots:
            slot = slots[0]
            rec[f"concept{slot}"] = concept
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = BOARD
            rec[f"concept{slot}"] = concept
        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for piece in (l2, f"{l2}-{l3}"):
            if piece in DESCS and piece not in desc:
                desc[piece] = DESCS[piece]
        rec[f"cc_hierarchy_{DATE}"] = f"{l2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": rec.get("name"), "slot": slot,
                      "category": BOARD, "concept": concept,
                      "legacy_added": not bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"cc_hierarchy_backup_{DATE}_{time.strftime('%H%M%S')}.json"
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
    plan = build_plan()
    member_set = members_from_loader()
    print(f"计划 {len(plan)} 只 / loader 成员 {len(member_set)} 只")
    by_l2 = Counter(v[0] for v in plan.values())
    print("二级:", dict(by_l2))
    for l2, m in GROUPS.items():
        print(f"  {l2}: " + "、".join(f"{l3}{len(csv_codes(cs))}" for l3, cs in m.items()))
    audit = apply_plan(data, plan, member_set, dry=not args.apply)
    out = ROOT / "t_io" / "validation" / "cc" / f"cc_hierarchy_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
