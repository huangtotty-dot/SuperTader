# -*- coding: utf-8 -*-
"""消费电子/电力/大消费桶内错三级（2026-12-06，第五批）。

来源：大桶 EM 分布普查（`t_io/cache/em_boards_20261206.json`）——
`消费电子/其他电子元件` 62 只里混着面板/背光、LED 显控、安防识别、车联网终端；
`电力/开关与成套设备` 混着变频器、车用电机；`大消费/食品其他` 混着 8 只
食品/饲料添加剂厂（owner 口径：`化工/精细化工-农化与添加剂`）。

只动有明确 EM/业务证据的，模糊的不碰（印刷包装/纺织设备留通用机械是
2026-12-06 机器人瘦身时 owner 定的口径，不动）。

用法：
    python stock_hunter/cleanup_electronics_l3_20261206.py            # dry-run
    python stock_hunter/cleanup_electronics_l3_20261206.py --apply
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
MARK = "electronics_l3_20261206"

# (code, 源板块, 源三级关键字, 目标板块, 目标三级, 理由)
MOVES = [
    # 食品/饲料添加剂 → 化工（owner 口径：农化与添加剂）
    ("300858", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "科拓生物：益生菌/食品添加剂"),
    ("301156", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "美农生物：饲料添加剂"),
    ("301206", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "三元生物：赤藓糖醇"),
    ("600866", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "星湖科技：核苷酸/氨基酸"),
    ("603079", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "圣达生物：生物素"),
    ("603235", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "天新药业：维生素 B"),
    ("605016", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "百龙创园：益生元"),
    ("605077", "大消费", "食品其他", "化工", "精细化工-农化与添加剂", "华康股份：木糖醇"),
    # 面板/背光
    ("300909", "消费电子", "其他电子元件", "消费电子", "光学与显示-显示面板与模组", "汇创达：背光模组"),
    ("301106", "消费电子", "其他电子元件", "消费电子", "光学与显示-显示面板与模组", "骏成科技：液晶显示模组"),
    ("301321", "消费电子", "其他电子元件", "消费电子", "光学与显示-显示面板与模组", "翰博高新：背光模组"),
    # LED 显控
    ("301391", "消费电子", "其他电子元件", "消费电子", "LED与照明-LED显示与背光", "卡莱特：LED 显示控制"),
    ("301589", "消费电子", "其他电子元件", "消费电子", "LED与照明-LED显示与背光", "诺瓦星云：LED 显示控制"),
    # 安防/识别 → AI 视觉
    ("300270", "消费电子", "其他电子元件", "AI应用", "AI视觉-AI视觉", "中威电子：安防视频"),
    ("300884", "消费电子", "其他电子元件", "AI应用", "AI视觉-AI视觉", "狄耐克：楼宇对讲/安防"),
    ("301330", "消费电子", "其他电子元件", "AI应用", "AI视觉-AI视觉", "熵基科技：生物识别"),
    ("688475", "消费电子", "其他电子元件", "AI应用", "AI视觉-AI视觉", "萤石网络：安防摄像头"),
    # 车联网终端 → 汽车电子
    ("301600", "消费电子", "其他电子元件", "汽车", "汽车电子与安全-电子电气与座舱", "慧翰股份：车联网 T-box"),
    ("688288", "消费电子", "其他电子元件", "汽车", "汽车电子与安全-电子电气与座舱", "鸿泉技术：商用车网联终端"),
    ("301608", "消费电子", "其他电子元件", "汽车", "汽车电子与安全-电子电气与座舱", "博实结：商用车监控终端"),
    # 电源
    ("301516", "消费电子", "其他电子元件", "电力", "电力电子与电源-电源与磁性组件", "中远通：通信电源"),
    # 整机/外设
    ("002052", "消费电子", "其他电子元件", "消费电子", "消费电子终端-智能终端与模组", "同洲电子：数字机顶盒"),
    ("002848", "消费电子", "其他电子元件", "消费电子", "消费电子终端-智能终端与模组", "高斯贝尔：数字电视终端"),
    ("301503", "消费电子", "其他电子元件", "消费电子", "消费电子终端-智能终端与模组", "智迪科技：键盘鼠标"),
    ("688696", "消费电子", "其他电子元件", "消费电子", "消费电子终端-品牌与AI硬件", "极米科技：智能投影"),
    ("301182", "消费电子", "其他电子元件", "消费电子", "消费电子制造-连接器与线材", "凯旺科技：安防连接器"),
    ("300543", "消费电子", "其他电子元件", "机器人", "电机电控与感知-电控", "朗科智能：智能控制器"),
    # 电力桶内
    ("300048", "电力", "开关与成套设备", "机器人", "电机电控与感知-电控", "合康新能：变频器"),
    ("301525", "电力", "开关与成套设备", "电力", "电力电子与电源-电力电子与电容", "儒竞科技：暖通变频控制"),
    ("603701", "电力", "开关与成套设备", "汽车", "汽车电子与安全-安全与三电", "德宏股份：车用发电机"),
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
    bad = [l3 for _, _, _, _, l3, _ in MOVES if l3 not in descs]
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
        if board == src:
            rec[f"concept{idx}"] = f"{l2}|{l3}"
        else:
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
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = f"{why}（2026-12-06 三级归位）"
        rec[MARK] = {"at": now, "from": f"{src}/{kw}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": f"{src}/{kw}",
                      "to": f"{board}/{l3}", "why": why})
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_electronics_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "electronics_l3_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
