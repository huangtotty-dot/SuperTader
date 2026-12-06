# -*- coding: utf-8 -*-
"""军工板块清轨交/两轮 + 军工电子回位（2026-12-06，第二批第一包）。

背景：12-05 自动填充把东财一级「铁路、船舶、航空航天和其他运输设备制造业」
整批映射到 `军工/地面装备与无人系统-地面兵装`，导致军工 165 只里混入：
  · 轨交设备 21 只（东财三级「轨交设备Ⅲ」：中国通号/交控科技/今创集团/晋西车轴…）
  · 两轮车 9 只（东财「摩托车」：爱玛科技/钱江摩托/隆鑫通用/涛涛车业…）
  · 另有工程机械/铝材/物流自动化各 1-3 只
反向：6 只军工电子、2 只军工信息化、1 只无人机动力被填到消费电子/电力/AI应用。

处置：
  · 新建三级 `重型与搬运装备-轨交装备`（挂通用机械；L2 不变，前端无需改），
    轨交 30 只迁入（21 只东财轨交设备 + 运达科技/思维列控/科安达/九州一轨/
    日月明/凯发电气/捷安高科/辉煌科技）；
  · 两轮车 9 只 → 汽车/整车与摩托-摩托与设计；
  · 铁建重工/宇通重工/林州重机 → 通用机械/重型装备；展鹏科技 → 通用机械/电梯部件；
  · 银邦股份 → 有色金属/工业金属-铝；昆船智能 → 机器人/智能装备与机床-自动化；
  · 军工电子 6 + 信息化 2 + 三瑞智能 1 → 军工对应三级；
  · 板块内错三级修正 6 只（中光学/新兴装备/晶品特装/银河电子/国瑞科技/迈信林）。

用法：
    python stock_hunter/cleanup_military_20261206.py            # dry-run
    python stock_hunter/cleanup_military_20261206.py --apply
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
MARK = "military_cleanup_20261206"
SRC = "军工"
NEW_L3 = "重型与搬运装备-轨交装备"
NEW_L3_DESC = "轨交装备：动车/机车车辆、信号与列控、牵引供电、轨道结构件与站台门。"

GM = "通用机械"
RAIL = NEW_L3
HEAVY = "重型与搬运装备-重型装备"
ELEV = "电梯与楼宇-电梯部件"
AUTO = "汽车"
MOTO = "整车与摩托-摩托与设计"
NONF = "有色金属"
AL = "工业金属-铝"
ROBOT = "机器人"
AUTO_EQ = "智能装备与机床-自动化"

MIL = "军工"
MIL_ELEC = "军工电子与元器件-连接器与被动元件"
MIL_CHIP = "军工电子与元器件-特种芯片与电源"
MIL_SPACE = "军工电子与元器件-航天电子与机电"
MIL_IR = "军工信息化与感知-红外与光电"
MIL_CMD = "军工信息化与感知-指挥控制与仿真"
MIL_NAV = "军工信息化与感知-通信与导航"
MIL_AIR = "航空装备-机载系统与零部件"
MIL_DRONE = "地面装备与无人系统-无人系统"
MIL_SHIP = "舰船与海洋防务-舰船动力与配套"

# code: (目标板块, 三级, 理由)
MOVES = {
    # ── 轨交设备 → 通用机械/轨交装备 ──
    "000008": (GM, RAIL, "神州高铁：轨交运维装备"),
    "000925": (GM, RAIL, "众合科技：轨交信号系统"),
    "001324": (GM, RAIL, "长青科技：轨交装备配套"),
    "300011": (GM, RAIL, "鼎汉技术：轨交电源/信号"),
    "300923": (GM, RAIL, "研奥股份：轨交电气设备"),
    "301016": (GM, RAIL, "雷尔伟：轨交车辆零部件"),
    "301048": (GM, RAIL, "金鹰重工：轨道工程机械"),
    "600495": (GM, RAIL, "晋西车轴：车轴/轮对"),
    "603111": (GM, RAIL, "康尼机电：轨交门系统"),
    "603500": (GM, RAIL, "祥和实业：轨交扣件"),
    "603680": (GM, RAIL, "今创集团：轨交内饰/装备"),
    "605298": (GM, RAIL, "必得科技：轨交车辆配套"),
    "688009": (GM, RAIL, "中国通号：轨交列控系统"),
    "688015": (GM, RAIL, "交控科技：CBTC 信号系统"),
    "688285": (GM, RAIL, "高铁电气：接触网/牵引供电"),
    "688367": (GM, RAIL, "工大高科：轨交信号与调度"),
    "688459": (GM, RAIL, "哈铁科技：轨交检测监测"),
    "688569": (GM, RAIL, "铁科轨道：高铁扣件"),
    "920027": (GM, RAIL, "交大铁发：轨交安全监测"),
    "920541": (GM, RAIL, "铁大科技：轨交信号"),
    "300851": (GM, RAIL, "交大思诺：轨交应答器/信号"),
    "300440": (GM, RAIL, "运达科技：轨交智能运维/仿真"),
    "603508": (GM, RAIL, "思维列控：LKJ 列控系统"),
    "002972": (GM, RAIL, "科安达：轨交计轴/防雷"),
    "688485": (GM, RAIL, "九州一轨：轨交减振降噪"),
    "300906": (GM, RAIL, "日月明：轨道检测设备"),
    "300407": (GM, RAIL, "凯发电气：轨交牵引供电自动化"),
    "300845": (GM, RAIL, "捷安高科：轨交实训仿真"),
    "002296": (GM, RAIL, "辉煌科技：轨交通信信号"),
    # ── 两轮车 → 汽车/摩托与设计 ──
    "000913": (AUTO, MOTO, "钱江摩托：摩托车"),
    "300994": (AUTO, MOTO, "久祺股份：自行车/两轮车"),
    "301322": (AUTO, MOTO, "绿通科技：高尔夫球车/场地车"),
    "301345": (AUTO, MOTO, "涛涛车业：全地形车/电动两轮"),
    "600099": (AUTO, MOTO, "林海股份：摩托车/通机"),
    "600679": (AUTO, MOTO, "上海凤凰：自行车"),
    "603529": (AUTO, MOTO, "爱玛科技：电动两轮车"),
    "603766": (AUTO, MOTO, "隆鑫通用：摩托车/通机"),
    "603787": (AUTO, MOTO, "新日股份：电动两轮车"),
    # ── 其他串板 ──
    "688425": (GM, HEAVY, "铁建重工：盾构机/隧道装备"),
    "600817": (GM, HEAVY, "宇通重工：工程机械/环卫装备"),
    "002535": (GM, HEAVY, "林州重机：煤矿机械"),
    "603488": (GM, ELEV, "展鹏科技：电梯门系统/站台门"),
    "300337": (NONF, AL, "银邦股份：铝复合材料"),
    "301311": (ROBOT, AUTO_EQ, "昆船智能：智能物流装备"),
    # ── 反向：其他板块的军工 → 军工 ──
    "301571": (MIL, MIL_IR, "国科天成：红外光电"),
    "688081": (MIL, MIL_CMD, "兴图新科：军工视频指挥"),
    "688282": (MIL, MIL_NAV, "理工导航：惯性导航"),
    "688439": (MIL, MIL_CHIP, "振华风光：军工特种芯片"),
    "688636": (MIL, MIL_SPACE, "智明达：嵌入式计算机"),
    "688788": (MIL, MIL_CMD, "科思科技：指挥控制"),
    "301696": (MIL, MIL_AIR, "三瑞智能：无人机动力系统"),
    "301213": (MIL, MIL_CMD, "观想科技：军工信息化"),
    "301592": (MIL, MIL_CMD, "六九一二：军工信息化"),
}

# 反向迁入的源板块（缺省源为军工）
SRC_OF = {
    "301571": "消费电子", "688081": "消费电子", "688282": "消费电子",
    "688439": "消费电子", "688636": "消费电子", "688788": "消费电子",
    "301696": "电力", "301213": "AI应用", "301592": "AI应用",
    "300851": "AI应用", "002296": "电力",
}

# 板块内错三级修正
RETAG = {
    "002189": (MIL, MIL_IR, "中光学：军用光电"),
    "002933": (MIL, MIL_AIR, "新兴装备：航空机载装备"),
    "688084": (MIL, MIL_DRONE, "晶品特装：军用无人系统/光电"),
    "002519": (MIL, MIL_SPACE, "银河电子：军工电子/机电"),
    "300600": (MIL, MIL_SHIP, "国瑞科技：船用电气"),
    "688685": (MIL, MIL_AIR, "迈信林：航空零部件"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if NEW_L3 not in descs and not args.apply:
        print(f"（dry-run）将登记新三级：{NEW_L3}")
    audit = []
    # 迁出
    for code, (board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        src = SRC_OF.get(code, SRC)
        slots, first = [], None
        moved = False
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat:
                continue
            if first is None:
                first = cat
            cons = _split(rec.get(f"concept{i}"))
            if cat == src:
                moved = True
                continue
            slots.append([cat, cons])
        if not moved:
            print(f"  ⏭ {code} {rec.get('name')} 不在{src}，跳过")
            continue
        l2 = l3.split("-")[0]
        slot = f"{l2}|{l3}"
        hit = [s for s in slots if s[0] == board]
        if hit:
            for x in (l2, l3):
                if x not in hit[0][1]:
                    hit[0][1].append(x)
        elif first == src:
            slots.insert(0, [board, [l2, l3]])
        else:
            slots.append([board, [l2, l3]])
        new = {k: v for k, v in rec.items()
               if not (k.startswith("category") and k[8:].isdigit())
               and not (k.startswith("concept") and k[7:].isdigit())}
        for idx, (cat, cons) in enumerate(slots, 1):
            new[f"category{idx}"] = cat
            new[f"concept{idx}"] = "|".join(cons)
        new["category"] = new.get("category1", "")
        new["concept"] = new.get("concept1", "")
        alive = {c for c, _ in slots} | {x for _, cs in slots for x in cs}
        d = {k: v for k, v in (rec.get("concept_desc") or {}).items()
             if k.split("-")[0] in alive or k in alive}
        d.setdefault(l2, descs.get(l2, ""))
        d.setdefault(l3, descs.get(l3, NEW_L3_DESC))
        new["concept_desc"] = d
        rs = {k: v for k, v in (rec.get("concept_reason") or {}).items()
              if k.split("|")[0] in alive or k in alive}
        rs[slot] = f"{why}。原槽系 2026-12-05 自动填充按 legacy 行业名映射，2026-12-06 纠正。"
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": SRC, "to": f"{board}/{l3}", "why": why}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}", "why": why})
    # 板块内改三级
    for code, (board, l3, why) in RETAG.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            continue
        done = False
        for i in range(1, 10):
            if rec.get(f"category{i}") != board:
                continue
            rec[f"concept{i}"] = f"{l3.split('-')[0]}|{l3}"
            done = True
            break
        if not done:
            continue
        d = dict(rec.get("concept_desc") or {})
        d.setdefault(l3.split("-")[0], descs.get(l3.split("-")[0], ""))
        d[l3] = descs.get(l3, d.get(l3, ""))
        rec["concept_desc"] = d
        rs = dict(rec.get("concept_reason") or {})
        rs[f"{l3.split('-')[0]}|{l3}"] = f"{why}（2026-12-06 修正三级）"
        rec["concept_reason"] = rs
        rec[MARK] = {"at": now, "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}", "why": why})
        print(f"  ✔ {code} {rec.get('name')}: → {board}/{l3}")
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    if NEW_L3 not in descs:
        descs[NEW_L3] = NEW_L3_DESC
        DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  已登记新三级：{NEW_L3}")
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_military_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "military_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "new_l3": NEW_L3,
                              "backup": str(bak)}, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
