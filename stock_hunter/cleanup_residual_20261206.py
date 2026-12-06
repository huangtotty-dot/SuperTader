# -*- coding: utf-8 -*-
"""残余串板归位 + 三级格式补全（2026-12-06，第三批）。

来源：`report_board_conflicts_20261206.py` 残余普查逐条人工复核（规则命中里挑出
真错挂、剔除「纺织机械→大消费」「检测服务→专业服务」这类规则误报），并补
12-05 填充时留下的一批「只有二级、没有三级」的槽位。

分三块：
  MOVES  板级迁移 24 只（含 3 只稀土永磁错挂地产）；
  RETAG  板块内三级修正 2 只；
  FIX    格式补全：扁二级/扁三级（信雅达/汉商集团/华民/京运通/光通信 7/PCB 1）。

用法：
    python stock_hunter/cleanup_residual_20261206.py            # dry-run
    python stock_hunter/cleanup_residual_20261206.py --apply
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
MARK = "residual_cleanup_20261206"

MOVES = {
    # 化工 → 轻工制造
    "002014": ("化工", "轻工制造", "造纸包装-包装印刷", "永新股份：塑料软包装"),
    "600210": ("化工", "轻工制造", "造纸包装-包装印刷", "紫江企业：包装容器"),
    "301198": ("化工", "轻工制造", "造纸包装-包装印刷", "喜悦智行：可循环包装"),
    "002790": ("化工", "轻工制造", "家居家具-家居", "瑞尔特：卫浴制品"),
    "003011": ("化工", "轻工制造", "家居家具-家居", "海象新材：PVC 地板"),
    "301356": ("化工", "轻工制造", "家居家具-家居", "天振股份：PVC 地板"),
    "605099": ("化工", "轻工制造", "家居家具-家居", "共创草坪：人造草坪"),
    "301595": ("化工", "轻工制造", "家居家具-家居", "太力科技：家居收纳用品"),
    # 大消费 → 交运物流
    "000905": ("大消费", "交运物流", "交运物流-航运港口", "厦门港务：港口装卸"),
    # 地产 → 通用机械
    "002282": ("地产", "通用机械", "基础件与工具-工具与模具", "博深股份：金刚石工具"),
    "300606": ("地产", "通用机械", "基础件与工具-工具与模具", "金太阳：磨具磨料"),
    "300823": ("地产", "通用机械", "重型与搬运装备-重型装备", "建科智能：钢筋加工装备"),
    "300865": ("地产", "通用机械", "重型与搬运装备-重型装备", "大宏立：破碎筛分设备"),
    "301601": ("地产", "通用机械", "重型与搬运装备-重型装备", "惠通科技：化纤/化工装备"),
    # 通用机械 → 环保与公用
    "300800": ("通用机械", "环保与公用", "环保与水务-环境治理", "力合科技：环境监测"),
    "688671": ("通用机械", "环保与公用", "环保与水务-环境治理", "碧兴物联：环境监测"),
    "300210": ("通用机械", "环保与公用", "环保与水务-环境治理", "森远股份：除雪/环卫装备"),
    "603282": ("通用机械", "环保与公用", "环保与水务-环境治理", "亚光股份：MVR 蒸发/环保设备"),
    # 大消费 → 地产
    "000069": ("大消费", "地产", "住宅开发-央国企与城投", "华侨城A：文旅+地产开发"),
    "600648": ("大消费", "地产", "商业地产与物业-商业地产", "外高桥：产业地产/园区"),
    # 环保与公用 → 石油
    "000968": ("环保与公用", "石油", "油气开采-勘探与技术", "蓝焰控股：煤层气开采"),
    "603223": ("环保与公用", "石油", "炼化与贸易-成品油销售", "恒通股份：LNG/油品贸易"),
    # 化工 → 有色金属
    "301323": ("化工", "有色金属", "其他材料与配套-金属新材料", "新莱福：磁性材料"),
    # 化工/PCB → 化工（七彩化学：颜料）
    "300758": ("PCB", "化工", "涂料与电子化学品-涂料与颜料", "七彩化学：高性能颜料"),
}

# 同一板块内的错挂：稀土永磁被 12-05 规则归到「地产-建材」
RETAG = {
    "000795": ("地产", "有色金属", "稀有金属-稀土", "英洛华：钕铁硼磁材"),
    "600366": ("地产", "有色金属", "稀有金属-稀土", "宁波韵升：钕铁硼磁材"),
    "688077": ("地产", "有色金属", "稀有金属-稀土", "大地熊：钕铁硼磁材"),
}

# 格式补全：code -> (board, 旧concept, 新三级, 理由)
FIX = {
    "600571": ("AI应用", "金融", "金融科技-银行IT与金融软件", "信雅达：银行 IT（原扁二级 IT服务Ⅱ）"),
    "600774": ("大消费", "大消费", "商贸零售-百货零售", "汉商集团：百货（原扁串 大消费_百货零售）"),
    "300345": ("光伏", "光伏", "硅料与硅片-硅片", "华民股份：硅片（原扁三级 硅料与硅片）"),
    "601908": ("光伏", "光伏", "硅料与硅片-硅片", "京运通：硅片（原扁三级 硅料与硅片）"),
    "003031": ("光通信", "光通信", "光芯片与光器件-光器件", "中瓷电子：光器件陶瓷外壳"),
    "300292": ("光通信", "光通信", "光连接与配套-光连接器", "吴通控股：射频连接器件"),
    "300398": ("光通信", "光通信", "光纤光缆-光纤", "飞凯材料：光纤涂覆材料"),
    "301196": ("光通信", "光通信", "光连接与配套-光连接器", "唯科科技：光模块精密件"),
    "301419": ("光通信", "光通信", "光连接与配套-光连接器", "阿莱德：通信器件"),
    "603738": ("光通信", "光通信", "光模块与CPO-电信与传输", "泰晶科技：光模块用晶振"),
    "688662": ("光通信", "光通信", "光芯片与光器件-光器件", "富信科技：光模块 TEC"),
    "300739": ("PCB", "PCB", "通用板与FPC-通用刚性板", "明阳电路：刚性板（原扁二级 通用板与FPC）"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot_of(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    bad = [l3 for _, (_, _, l3, _) in MOVES.items() if l3 not in descs]
    bad += [l3 for _, (_, _, l3, _) in RETAG.items() if l3 not in descs]
    bad += [l3 for _, (_, _, l3, _) in FIX.items() if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{sorted(set(bad))[:5]}")
    audit = []

    def rec_of(code):
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
        return rec

    for code, (src, board, l3, why) in {**MOVES, **{k: v for k, v in RETAG.items()}}.items():
        rec = rec_of(code)
        if rec is None:
            continue
        idx = _slot_of(rec, src)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {src}，跳过")
            continue
        l2 = l3.split("-")[0]
        concept = f"{l2}|{l3}"
        tidx = _slot_of(rec, board)
        if tidx is not None and tidx != idx:
            cons = _split(rec.get(f"concept{tidx}"))
            for x in (l2, l3):
                if x not in cons:
                    cons.append(x)
            rec[f"concept{tidx}"] = "|".join(cons)
            rec.pop(f"category{idx}", None)
            rec.pop(f"concept{idx}", None)
        else:
            rec[f"category{idx}"] = board
            rec[f"concept{idx}"] = concept
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            d.setdefault(piece, descs.get(piece, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[concept] = f"{why}（2026-12-06 串板归位）"
        rec[MARK] = {"at": now, "from": f"{src}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": src,
                      "to": f"{board}/{l3}", "why": why})

    for code, (old_board, board, l3, why) in FIX.items():
        rec = rec_of(code)
        if rec is None:
            continue
        idx = _slot_of(rec, old_board)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {old_board}，跳过")
            continue
        l2 = l3.split("-")[0]
        concept = f"{l2}|{l3}"
        rec[f"category{idx}"] = board
        rec[f"concept{idx}"] = concept
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            d.setdefault(piece, descs.get(piece, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[concept] = f"{why}（2026-12-06 格式补全）"
        rec[MARK] = {"at": now, "from": f"{old_board}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": old_board,
                      "to": f"{board}/{l3}", "why": why})

    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_residual_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "residual_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
