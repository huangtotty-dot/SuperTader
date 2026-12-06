# -*- coding: utf-8 -*-
"""汽车「底盘结构」大桶归位 + 医药桶内错三级（2026-12-06，第四批）。

背景：12-05 自动填充把「汽车制造业/汽车零部件」整批落到
`汽车/底盘与传动-底盘结构`（83 只），里面混着整车、内外饰、电子、热管理、
传动、压铸、三电——和化工「基础与中间体」同型的大桶病。本脚本按东财三级
+ 逐只业务归到汽车板块内正确三级；只有真底盘件（悬架/转向节/弹簧/减震/
冲压底盘件）留在底盘结构。

医药桶内：「兽药/动物疫苗」7 只 → 大农业（新建三级 `饲料与动保-动物保健`）；
包装 1 只 → 轻工；维生素/植物提取 → 原料药；*ST康乐 → 疫苗。

用法：
    python stock_hunter/cleanup_auto_pharma_l3_20261206.py            # dry-run
    python stock_hunter/cleanup_auto_pharma_l3_20261206.py --apply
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
MARK = "auto_parts_l3_20261206"
NEW_L3 = "饲料与动保-动物保健"
NEW_L3_DESC = "兽药、动物疫苗与动物保健服务。"

# (code, 源板块, 目标板块, 目标三级, 理由)
MOVES = {
    # 整车
    "000625": ("汽车", "汽车", "整车与摩托-乘用车", "长安汽车：乘用车"),
    "301039": ("汽车", "汽车", "整车与摩托-商用车", "中集车辆：专用车/挂车"),
    "600006": ("汽车", "汽车", "整车与摩托-商用车", "东风股份：轻卡"),
    "600375": ("汽车", "汽车", "整车与摩托-商用车", "汉马科技：重卡"),
    # 内外饰
    "300978": ("汽车", "汽车", "车身与内外饰-内外饰件", "东箭科技：车身附件"),
    "301173": ("汽车", "汽车", "车身与内外饰-内外饰件", "毓恬冠佳：天窗"),
    "603085": ("汽车", "汽车", "车身与内外饰-内外饰件", "天成自控：座椅"),
    "603409": ("汽车", "汽车", "车身与内外饰-内外饰件", "汇通控股：内饰件"),
    "002662": ("汽车", "汽车", "车身与内外饰-内外饰件", "峰璟股份：内饰件"),
    "600742": ("汽车", "汽车", "车身与内外饰-内外饰件", "富维股份：内外饰"),
    # 车身冲压
    "301552": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "科力装备：车门/车身件"),
    "002537": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "海联金汇：车身冲压件"),
    "002965": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "祥鑫科技：冲压结构件"),
    "300926": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "博俊科技：冲压件"),
    "001311": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "多利科技：冲压件"),
    "601279": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "英利汽车：冲压件"),
    "603190": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "亚通精工：冲压件"),
    "603210": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "泰鸿万立：冲压件"),
    "603768": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "常青股份：冲压件"),
    "301535": ("汽车", "汽车", "车身与内外饰-车身与冲压件", "浙江华远：锁扣/紧固件"),
    # 电子电气与座舱
    "002920": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "德赛西威：座舱/智驾电子"),
    "300863": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "卡倍亿：汽车线缆"),
    "301631": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "壹连科技：连接器/线束"),
    "300585": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "奥联电子：电子油门/传感器"),
    "300507": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "苏奥传感：汽车传感器"),
    "603448": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "天博智能：汽车电子"),
    "603202": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "天有为：仪表"),
    "605005": ("汽车", "汽车", "汽车电子与安全-电子电气与座舱", "合兴股份：连接器"),
    # 安全与三电
    "688280": ("汽车", "汽车", "汽车电子与安全-安全与三电", "精进电动：驱动电机"),
    "301656": ("汽车", "汽车", "汽车电子与安全-安全与三电", "联合动力：电驱系统"),
    "301680": ("汽车", "汽车", "汽车电子与安全-安全与三电", "固德电材：电机绝缘材料"),
    "301581": ("汽车", "汽车", "汽车电子与安全-安全与三电", "黄山谷捷：功率模块散热基板"),
    # 热管理与管路
    "301397": ("汽车", "汽车", "发动机与热管理-热管理与管路", "溯联股份：汽车管路"),
    "301560": ("汽车", "汽车", "发动机与热管理-热管理与管路", "众捷汽车：热管理"),
    "603107": ("汽车", "汽车", "发动机与热管理-热管理与管路", "上海汽配：空调管路"),
    "600151": ("汽车", "汽车", "发动机与热管理-热管理与管路", "航天机电：汽车空调管路"),
    "002239": ("汽车", "汽车", "发动机与热管理-热管理与管路", "奥特佳：空调压缩机"),
    "301181": ("汽车", "汽车", "发动机与热管理-热管理与管路", "标榜股份：汽车管路"),
    "600523": ("汽车", "汽车", "发动机与热管理-热管理与管路", "贵航股份：密封/热交换"),
    "920195": ("汽车", "汽车", "发动机与热管理-热管理与管路", "三祥科技：汽车胶管"),
    "920271": ("汽车", "汽车", "发动机与热管理-热管理与管路", "邦德股份：热交换器"),
    # 发动机
    "300694": ("汽车", "汽车", "发动机与热管理-发动机零部件", "蠡湖股份：涡轮增压器壳"),
    "300733": ("汽车", "汽车", "发动机与热管理-发动机零部件", "西菱动力：连杆/涡轮"),
    "301170": ("汽车", "汽车", "发动机与热管理-发动机零部件", "锡南科技：涡轮壳"),
    "301192": ("汽车", "汽车", "发动机与热管理-发动机零部件", "泰祥股份：主轴承盖"),
    "600698": ("汽车", "汽车", "发动机与热管理-发动机零部件", "湖南天雁：涡轮增压器"),
    "920000": ("汽车", "汽车", "发动机与热管理-发动机零部件", "安徽凤凰：滤清器"),
    "920837": ("汽车", "汽车", "发动机与热管理-发动机零部件", "华原股份：滤清器"),
    "000581": ("汽车", "汽车", "发动机与热管理-发动机零部件", "威孚高科：燃油喷射/尾气"),
    "600960": ("汽车", "汽车", "发动机与热管理-发动机零部件", "渤海汽车：活塞/缸体"),
    # 传动
    "300258": ("汽车", "汽车", "底盘与传动-传动与离合", "精锻科技：精锻齿轮"),
    "920086": ("汽车", "汽车", "底盘与传动-传动与离合", "科马材料：离合器摩擦材料"),
    "920378": ("汽车", "汽车", "底盘与传动-传动与离合", "泰德股份：汽车轴承"),
    "920454": ("汽车", "汽车", "底盘与传动-传动与离合", "同心传动：传动轴"),
    "301007": ("汽车", "汽车", "底盘与传动-传动与离合", "德迈仕：精密轴"),
    "920221": ("汽车", "汽车", "底盘与传动-传动与离合", "易实精密：减速器精密件"),
    # 轮毂与压铸
    "300176": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "鸿特科技：铝压铸"),
    "301229": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "纽泰格：铝压铸"),
    "002101": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "广东鸿图：铝压铸"),
    "600933": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "爱柯迪：铝压铸"),
    "603982": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "泉峰汽车：铝压铸"),
    "002725": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "跃岭股份：铝合金轮毂"),
    "301539": ("汽车", "汽车", "车轮轮胎与压铸-轮毂与压铸", "宏鑫科技：锻造轮毂"),
    # 制动
    "603596": ("汽车", "汽车", "底盘与传动-转向与制动", "伯特利：线控制动"),
    # 装备
    "300988": ("汽车", "汽车", "制造装备-装备与模具", "津荣天宇：精密冲压/模具"),
    # 医药桶内
    "002688": ("医药", "大农业", NEW_L3, "金河生物：兽药"),
    "300119": ("医药", "大农业", NEW_L3, "瑞普生物：兽药/动物疫苗"),
    "600195": ("医药", "大农业", NEW_L3, "中牧股份：兽药/动物疫苗"),
    "600201": ("医药", "大农业", NEW_L3, "生物股份：动物疫苗"),
    "300871": ("医药", "大农业", NEW_L3, "回盛生物：兽药"),
    "603566": ("医药", "大农业", NEW_L3, "普莱柯：动物疫苗"),
    "688526": ("医药", "大农业", NEW_L3, "科前生物：动物疫苗"),
    "601515": ("医药", "轻工制造", "造纸包装-包装印刷", "衢州东峰：烟标/药包印刷"),
    "002001": ("医药", "医药", "创新药与生物制药-原料药", "新和成：维生素原料"),
    "002166": ("医药", "医药", "创新药与生物制药-原料药", "莱茵生物：植物提取"),
    "920575": ("医药", "医药", "创新药与生物制药-疫苗", "*ST康乐：疫苗"),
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
    bad = [l3 for _, (_, _, l3, _) in MOVES.items() if l3 not in descs and l3 != NEW_L3]
    if bad:
        raise SystemExit(f"目标三级未登记：{sorted(set(bad))[:5]}")
    audit = []
    seen_auto = 0
    for code, (src, board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        idx = _slot_of(rec, src)
        if idx is None:
            print(f"  ⏭ {code} {rec.get('name')} 不在 {src}，跳过")
            continue
        cons = _split(rec.get(f"concept{idx}"))
        if src == "汽车" and not any("底盘结构" in x for x in cons):
            print(f"  ⏭ {code} {rec.get('name')} 已不是底盘结构，跳过")
            continue
        if src == "医药" and not any("化学制药" in x for x in cons):
            print(f"  ⏭ {code} {rec.get('name')} 已不是化学制药，跳过")
            continue
        if src != board:
            rec.pop(f"category{idx}", None)
            rec.pop(f"concept{idx}", None)
            tidx = _slot_of(rec, board)
            l2 = l3.split("-")[0]
            if tidx is not None:
                tcons = _split(rec.get(f"concept{tidx}"))
                for x in (l2, l3):
                    if x not in tcons:
                        tcons.append(x)
                rec[f"concept{tidx}"] = "|".join(tcons)
            else:
                # 找空槽
                free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
                rec[f"category{free}"] = board
                rec[f"concept{free}"] = f"{l2}|{l3}"
        else:
            rec[f"concept{idx}"] = f"{l3.split('-')[0]}|{l3}"
        d = dict(rec.get("concept_desc") or {})
        l2 = l3.split("-")[0]
        for piece in (l2, l3):
            d.setdefault(piece, descs.get(piece, NEW_L3_DESC if piece == NEW_L3 else ""))
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = f"{why}。原槽系 2026-12-05 " \
                                                            f"自动填充默认值，2026-12-06 按业务归位。"
        rec[MARK] = {"at": now, "from": f"{src}", "to": f"{board}/{l3}", "why": why}
        rec["updated_at"] = now
        if src == "汽车":
            seen_auto += 1
        audit.append({"code": code, "name": rec.get("name"), "from": src,
                      "to": f"{board}/{l3}", "why": why})
    left = [c for c, r in data.items() if isinstance(r, dict)
            and any(r.get(f"category{i}") == "汽车" and "底盘结构" in str(r.get(f"concept{i}"))
                    for i in range(1, 10))]
    print(f"共 {len(audit)} 处（汽车 {seen_auto}）；底盘结构剩 {len(left)} 只；"
          f"{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    if NEW_L3 not in descs:
        descs[NEW_L3] = NEW_L3_DESC
        print(f"  已登记新三级：{NEW_L3}")
    DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_auto_pharma_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "auto_pharma_l3_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "left_chassis": left,
                              "new_l3": NEW_L3, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
