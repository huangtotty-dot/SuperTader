# -*- coding: utf-8 -*-
"""化工「精细化工-基础与中间体」大桶细分（2026-12-06，第三包）。

桶内 140 只里大量是 12-05 自动填充落进来的具体子行业：
  · 化妆品 10、农药 10、化肥 5、电池材料 2、环保 2、煤化工 1、汽车化学品 1
    —— 本来就该在别的板块（板级迁移）；
  · 氯碱与纯碱 6、磷化工与无机盐 7、染料与助剂 5、民爆 4、涂料与颜料 9、
    塑料与橡胶 17、电子化学品 1、工业气体 1、农化与添加剂 2
    —— 留在化工板块内换三级。
其余确属通用中间体/助剂的仍留在「基础与中间体」。

依据：东财行业链缓存 `t_io/cache/em_boards_20261206.json`（12-05 填充股全覆盖）。

用法：
    python stock_hunter/cleanup_chem_bucket_20261206.py            # dry-run
    python stock_hunter/cleanup_chem_bucket_20261206.py --apply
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
MARK = "chem_bucket_split_20261206"
SRC = "化工"
SRC_CONCEPT = "精细化工|精细化工-基础与中间体"

# 板级迁移：(code, 目标板块, 三级, 理由)
MOVES = {
    "300957": ("大消费", "服装化妆品-化妆品", "贝泰妮：功效护肤"),
    "301371": ("大消费", "服装化妆品-化妆品", "敷尔佳：医用敷料/护肤"),
    "600223": ("大消费", "服装化妆品-化妆品", "福瑞达：化妆品+原料"),
    "600315": ("大消费", "服装化妆品-化妆品", "上海家化：日化"),
    "603605": ("大消费", "服装化妆品-化妆品", "珀莱雅：护肤"),
    "300132": ("大消费", "服装化妆品-化妆品", "诺斯贝尔：化妆品 ODM"),
    "300955": ("大消费", "服装化妆品-化妆品", "嘉亨家化：化妆品包装/ODM"),
    "600249": ("大消费", "服装化妆品-化妆品", "两面针：牙膏/日化"),
    "603193": ("大消费", "服装化妆品-化妆品", "润本股份：驱蚊/婴童护理"),
    "301108": ("大消费", "服装化妆品-化妆品", "洁雅股份：湿巾/个护"),
    "002391": ("大农业", "农资与农药-农药", "长青股份：农药"),
    "002734": ("大农业", "农资与农药-农药", "利民股份：农药"),
    "300575": ("大农业", "农资与农药-农药", "中旗股份：农药"),
    "300796": ("大农业", "农资与农药-农药", "贝斯美：农药中间体"),
    "301665": ("大农业", "农资与农药-农药", "泰禾股份：农药"),
    "600486": ("大农业", "农资与农药-农药", "扬农化工：农药"),
    "600731": ("大农业", "农资与农药-农药", "湖南海利：农药"),
    "603585": ("大农业", "农资与农药-农药", "苏利股份：农药"),
    "603599": ("大农业", "农资与农药-农药", "广信股份：农药"),
    "300261": ("大农业", "农资与农药-农药", "雅本化学：农药中间体"),
    "000902": ("大农业", "农资与农药-磷复肥", "新洋丰：磷复肥"),
    "002170": ("大农业", "农资与农药-磷复肥", "芭田股份：复合肥"),
    "002588": ("大农业", "农资与农药-磷复肥", "史丹利：复合肥"),
    "600331": ("大农业", "农资与农药-磷复肥", "宏达股份：磷化工"),
    "000893": ("大农业", "农资与农药-磷复肥", "亚钾国际：钾肥"),
    "301238": ("电池", "电解液与添加剂-电解液", "瑞泰新材：电解液"),
    "688116": ("电池", "辅材与结构件-其他辅材", "天奈科技：导电剂"),
    "300437": ("环保与公用", "环保与水务-环境治理", "清水源：水处理剂"),
    "688659": ("环保与公用", "环保与水务-环境治理", "元琛科技：除尘滤料"),
    "600989": ("煤化工", "能源化工-煤化工", "宝丰能源：煤制烯烃"),
    "002666": ("汽车", "发动机与热管理-热管理与管路", "德联集团：汽车化学品"),
}

# 板块内三级修正：(code, 三级, 理由)
RETAG = {
    "002386": ("精细化工-氯碱与纯碱", "天原股份：氯碱/PVC"),
    "600618": ("精细化工-氯碱与纯碱", "氯碱化工：烧碱/PVC"),
    "600935": ("精细化工-氯碱与纯碱", "华塑股份：氯碱/PVC"),
    "000822": ("精细化工-氯碱与纯碱", "山东海化：纯碱"),
    "601065": ("精细化工-氯碱与纯碱", "江盐集团：纯碱/盐"),
    "600328": ("精细化工-氯碱与纯碱", "中盐化工：纯碱/氯碱"),
    "003017": ("精细化工-磷化工与无机盐", "大洋生物：碳酸钾"),
    "600367": ("精细化工-磷化工与无机盐", "红星发展：钡盐"),
    "600714": ("精细化工-磷化工与无机盐", "金瑞矿业：锶盐"),
    "603299": ("精细化工-磷化工与无机盐", "苏盐井神：工业盐"),
    "002895": ("精细化工-磷化工与无机盐", "川恒股份：磷化工"),
    "301256": ("精细化工-磷化工与无机盐", "华融化学：氢氧化钾"),
    "603067": ("精细化工-磷化工与无机盐", "振华股份：铬盐"),
    "300107": ("精细化工-染料与助剂", "建新股份：染料中间体"),
    "600352": ("精细化工-染料与助剂", "浙江龙盛：染料"),
    "002054": ("精细化工-染料与助剂", "德美化工：纺织助剂"),
    "603004": ("精细化工-染料与助剂", "鼎龙科技：染料中间体"),
    "920206": ("精细化工-染料与助剂", "彩客科技：染料中间体"),
    "002096": ("精细化工-民爆", "易普力：民爆"),
    "003002": ("精细化工-民爆", "壶化股份：民爆"),
    "603227": ("精细化工-民爆", "雪峰科技：民爆"),
    "603977": ("精细化工-民爆", "国泰集团：民爆"),
    "002136": ("涂料与电子化学品-涂料与颜料", "安纳达：钛白粉"),
    "002145": ("涂料与电子化学品-涂料与颜料", "钛能化学：钛白粉"),
    "300891": ("涂料与电子化学品-涂料与颜料", "惠云钛业：钛白粉"),
    "600727": ("涂料与电子化学品-涂料与颜料", "鲁北化工：钛白粉"),
    "301683": ("涂料与电子化学品-涂料与颜料", "慧谷新材：涂料"),
    "603062": ("涂料与电子化学品-涂料与颜料", "麦加芯彩：工业涂料"),
    "688129": ("涂料与电子化学品-涂料与颜料", "东来技术：汽车涂料"),
    "000545": ("涂料与电子化学品-涂料与颜料", "金浦钛业：钛白粉"),
    "688571": ("涂料与电子化学品-涂料与颜料", "杭华股份：油墨"),
    "002753": ("高分子材料-塑料与橡胶", "永东股份：炭黑"),
    "605183": ("高分子材料-塑料与橡胶", "确成股份：白炭黑"),
    "300848": ("高分子材料-塑料与橡胶", "美瑞新材：TPU"),
    "603041": ("高分子材料-塑料与橡胶", "美思德：聚氨酯助剂"),
    "301090": ("高分子材料-塑料与橡胶", "华润材料：PET"),
    "605008": ("高分子材料-塑料与橡胶", "长鸿高科：PBAT"),
    "301555": ("高分子材料-塑料与橡胶", "惠柏新材：环氧树脂"),
    "688716": ("高分子材料-塑料与橡胶", "中研股份：PEEK"),
    "301283": ("高分子材料-塑料与橡胶", "聚胶股份：胶黏剂"),
    "300478": ("高分子材料-塑料与橡胶", "杭州高新：电缆料"),
    "301216": ("高分子材料-塑料与橡胶", "万凯新材：PET"),
    "002165": ("高分子材料-塑料与橡胶", "红宝丽：聚氨酯/环氧丙烷"),
    "300200": ("高分子材料-塑料与橡胶", "高盟新材：胶黏剂"),
    "301395": ("高分子材料-塑料与橡胶", "仁信新材：聚苯乙烯"),
    "301149": ("高分子材料-塑料与橡胶", "隆华新材：聚醚"),
    "301077": ("高分子材料-塑料与橡胶", "星华新材：反光材料"),
    "603330": ("高分子材料-塑料与橡胶", "天洋新材：热熔胶/胶膜"),
    "920402": ("涂料与电子化学品-电子化学品", "硅烷科技：电子级硅烷"),
    "301286": ("精细化工-工业气体", "侨源股份：工业气体"),
    "301688": ("精细化工-农化与添加剂", "格林生物：香料"),
    "600299": ("精细化工-农化与添加剂", "安迪苏：蛋氨酸"),
}


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot_of(rec, board):
    for i in range(1, 10):
        if rec.get(f"category{i}") == board:
            return i, _split(rec.get(f"concept{i}"))
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    data = json.loads(WL.read_text(encoding="utf-8"))
    descs = json.loads(DESC_FP.read_text(encoding="utf-8"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    bad = [l3 for _, (_, l3, _) in MOVES.items() if l3 not in descs]
    bad += [l3 for _, (l3, _) in RETAG.items() if l3 not in descs]
    if bad:
        raise SystemExit(f"目标三级未登记：{sorted(set(bad))[:5]}")
    audit = []
    # 板级迁移
    for code, (board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        idx, cons = _slot_of(rec, SRC)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {SRC}，跳过")
            continue
        if not any("基础与中间体" in x for x in cons):
            print(f"  ⏭ {code} {rec.get('name')} 已不是基础与中间体，跳过")
            continue
        l2 = l3.split("-")[0]
        concept = f"{l2}|{l3}"
        # 原槽改写为目标板块；若目标板块已有槽位则合并
        tidx, tcons = _slot_of(rec, board)
        if tidx is not None and tidx != idx:
            for x in (l2, l3):
                if x not in tcons:
                    tcons.append(x)
            rec[f"concept{tidx}"] = "|".join(tcons)
            rec.pop(f"category{idx}", None)
            rec.pop(f"concept{idx}", None)
        else:
            rec[f"category{idx}"] = board
            rec[f"concept{idx}"] = concept
        audit.append({"code": code, "name": rec.get("name"), "from": f"{SRC}/{SRC_CONCEPT}",
                      "to": f"{board}/{l3}", "why": why})
        rec.setdefault("concept_reason", {})[concept] = f"{why}。原「精细化工-基础与中间体」" \
                                                        f"系 2026-12-05 自动填充，2026-12-06 归位。"
        rec[MARK] = {"at": now, "from": f"{SRC}/{SRC_CONCEPT}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
    # 板块内三级
    for code, (l3, why) in RETAG.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            continue
        idx, cons = _slot_of(rec, SRC)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {SRC}，跳过")
            continue
        if not any("基础与中间体" in x for x in cons):
            print(f"  ⏭ {code} {rec.get('name')} 已不是基础与中间体，跳过")
            continue
        l2 = l3.split("-")[0]
        concept = f"{l2}|{l3}"
        rec[f"concept{idx}"] = concept
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            d.setdefault(piece, descs.get(piece, ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[concept] = f"{why}（2026-12-06 三级细分）"
        rec[MARK] = {"at": now, "from": f"{SRC}/{SRC_CONCEPT}", "to": f"{SRC}/{l3}", "why": why}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": f"{SRC}/{SRC_CONCEPT}",
                      "to": f"{SRC}/{l3}", "why": why})
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    left = [c for c, r in data.items() if isinstance(r, dict)
            and any(r.get(f"category{i}") == SRC and "基础与中间体" in str(r.get(f"concept{i}"))
                    for i in range(1, 10))]
    print(f"细分后仍留在基础与中间体：{len(left)} 只")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_chem_bucket_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "chem_bucket_split_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "left": left, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
