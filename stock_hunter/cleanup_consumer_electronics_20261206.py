# -*- coding: utf-8 -*-
"""消费电子-其他电子元件 38 只归组（2026-12-06，第十八批）。

`被动元件与精密件-其他电子元件` 38 只里混着 LED 显示、电池正极、汽车电子、
电子分销、稀土磁材、金融机具等；板内还有组装/结构件/声学/连接器错位。

板内 13 处；出板 21 处。

用法：
    python stock_hunter/cleanup_consumer_electronics_20261206.py            # dry-run
    python stock_hunter/cleanup_consumer_electronics_20261206.py --apply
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
MARK = "consumer_electronics_cleanup_20261206"
OLD = "被动元件与精密件-其他电子元件"

# 板内：(code, 新二级, 新三级, 理由)
INBOARD = [
    ("301275", "消费电子终端", "消费电子终端-智能终端与模组", "汉朔科技：电子价签/智能终端"),
    ("301314", "被动元件与精密件", "被动元件与精密件-被动元件", "科瑞思：网络变压器/电感"),
    ("301359", "被动元件与精密件", "被动元件与精密件-被动元件", "东南电子：微动开关"),
    ("300991", "消费电子制造", "消费电子制造-连接器与线材", "创益通：精密连接器"),
    ("301491", "消费电子制造", "消费电子制造-声学与功能件", "汉桑科技：音频产品"),
    ("300793", "消费电子制造", "消费电子制造-声学与功能件", "佳禾智能：声学产品/耳机"),
    ("002369", "消费电子制造", "消费电子制造-组装与EMS", "卓翼科技：消费电子 EMS"),
    ("300128", "消费电子制造", "消费电子制造-组装与EMS", "锦富技术：显示模组/组装"),
    ("300256", "消费电子制造", "消费电子制造-组装与EMS", "星星科技：视窗防护/组装"),
    ("300787", "消费电子制造", "消费电子制造-组装与EMS", "海能实业：消费电子组装"),
    ("600130", "消费电子制造", "消费电子制造-组装与EMS", "波导股份：手机/消费电子组装"),
    ("688210", "消费电子制造", "消费电子制造-精密结构件", "统联精密：精密结构件"),
    ("300968", "消费电子制造", "消费电子制造-精密结构件", "格林精密：精密结构件"),
]

# 出板：(code, 目标板块, 目标分段, 理由)
OUT = [
    ("002587", "消费电子", ["LED与照明", "LED与照明-LED显示与背光"], "奥拓电子：LED 显示屏"),
    ("300232", "消费电子", ["LED与照明", "LED与照明-LED显示与背光"], "洲明科技：LED 显示"),
    ("300389", "消费电子", ["LED与照明", "LED与照明-LED显示与背光"], "艾比森：LED 显示屏"),
    ("300940", "消费电子", ["LED与照明", "LED与照明-LED显示与背光"], "南极光：LED 背光模组"),
    ("300582", "消费电子", ["LED与照明", "LED与照明-照明应用"], "英飞特：LED 驱动电源"),
    ("688275", "电池", ["正极材料", "正极材料-磷酸铁锂"], "万润新能：磷酸铁锂正极"),
    ("688778", "电池", ["正极材料", "正极材料-三元与钴锰正极"], "厦钨新能：三元正极"),
    ("688326", "汽车", ["汽车电子与安全", "汽车电子与安全-电子电气与座舱"], "经纬恒润：汽车电子"),
    ("688208", "汽车", ["汽车电子与安全", "汽车电子与安全-电子电气与座舱"], "道通科技：汽车诊断"),
    ("688450", "电力", ["电网设备", "电网设备-智能电网与自动化"], "光格科技：电力智能运维"),
    ("002859", "半导体", ["半导体材料", "半导体材料-封装材料"], "洁美科技：电子封装材料"),
    ("301531", "有色金属", ["其他材料与配套", "其他材料与配套-金属新材料"], "春光集团：磁性材料"),
    ("301622", "有色金属", ["稀有金属", "稀有金属-稀土"], "英思特：稀土永磁器件"),
    ("002104", "金融", ["金融科技", "金融科技-支付认证与财税"], "恒宝股份：智能卡/数字人民币"),
    ("300546", "金融", ["金融科技", "金融科技-支付认证与财税"], "雄帝科技：身份识别/金融机具"),
    ("300131", "半导体", ["半导体分销与供应链", "半导体分销与供应链-授权分销与供应链"], "英唐智控：电子元器件分销"),
    ("300184", "半导体", ["半导体分销与供应链", "半导体分销与供应链-授权分销与供应链"], "力源信息：电子元器件分销"),
    ("301563", "半导体", ["半导体分销与供应链", "半导体分销与供应链-授权分销与供应链"], "云汉芯城：电子元器件分销"),
    ("603933", "半导体", ["半导体分销与供应链", "半导体分销与供应链-授权分销与供应链"], "睿能科技：MCU 分销"),
    ("301687", "化工", ["高分子材料", "高分子材料-塑料与橡胶"], "新广益：功能性膜材料"),
    ("300701", "物理AI", ["物理AI_传感器"], "森霸传感：光电传感器"),
]


def _split(s):
    return [x for x in str(s or "").split("|") if x]


def _slot(rec, board):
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

    for code, l2, l3, why in INBOARD:
        rec = data.get(code) or {}
        idx = _slot(rec, "消费电子")
        if idx is None or OLD not in _split(rec.get(f"concept{idx}")):
            raise SystemExit(f"{code} 不在其他电子元件")
    for code, board, segs, why in OUT:
        if code not in data:
            raise SystemExit(f"缺记录 {code}")
        for s in segs:
            if "-" in s and s not in descs:
                raise SystemExit(f"目标三级未登记：{s}")

    audit = []
    for code, l2, l3, why in INBOARD:
        rec = data[code]
        idx = _slot(rec, "消费电子")
        segs = _split(rec.get(f"concept{idx}"))
        segs.remove(OLD)
        if l2 not in segs:
            segs.append(l2)
        if l3 not in segs:
            segs.append(l3)
        segs = [s for s in segs
                if "-" in s or any(o.startswith(s + "-") for o in segs if o != s)]
        rec[f"concept{idx}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in (l2, l3):
            if piece in descs:
                d.setdefault(piece, descs[piece])
        rec["concept_desc"] = d
        rec.setdefault("concept_reason", {})[f"{l2}|{l3}"] = \
            f"{why}（2026-12-06 其他电子元件归组）"
        rec[MARK] = {"at": now, "from": OLD, "to": l3}
        rec["updated_at"] = now
        audit.append({"code": code, "name": rec.get("name"), "from": OLD, "to": l3})
        print(f"  {code} {rec.get('name')}: → {l3}")

    for code, board, segs, why in OUT:
        rec = data[code]
        for i in range(1, 10):
            if rec.get(f"category{i}") == "消费电子":
                cs = _split(rec.get(f"concept{i}"))
                if OLD in cs:
                    cs.remove(OLD)
                    cs = [s for s in cs
                           if "-" in s or any(o.startswith(s + "-") for o in cs if o != s)]
                    if cs:
                        rec[f"concept{i}"] = "|".join(cs)
                    else:
                        rec.pop(f"category{i}", None)
                        rec.pop(f"concept{i}", None)
        idx = _slot(rec, board)
        if idx is not None:
            cur = _split(rec.get(f"concept{idx}"))
            cur += [s for s in segs if s not in cur]
            rec[f"concept{idx}"] = "|".join(cur)
        else:
            free = next(i for i in range(1, 10) if not rec.get(f"category{i}"))
            rec[f"category{free}"] = board
            rec[f"concept{free}"] = "|".join(segs)
        d = dict(rec.get("concept_desc") or {})
        for piece in segs:
            if piece in descs:
                d.setdefault(piece, descs[piece])
        rec["concept_desc"] = d
        key = f"{segs[0]}|{segs[1]}" if len(segs) > 1 else segs[0]
        rec.setdefault("concept_reason", {})[key] = \
            f"{why}（2026-12-06 其他电子元件归组）"
        rec[MARK] = {"at": now, "from": "消费电子/其他电子元件", "to": f"{board}/{segs[-1]}"}
        rec["updated_at"] = now
        rec["category"] = rec.get("category1") or ""
        rec["concept"] = rec.get("concept1") or ""
        audit.append({"code": code, "name": rec.get("name"),
                      "from": "消费电子/其他电子元件", "to": f"{board}/{segs[-1]}"})
        print(f"  {code} {rec.get('name')}: 消费电子 → {board}/{segs[-1]}")

    print(f"\n共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_consumer_elec_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "consumer_electronics_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "backup": str(bak)},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
