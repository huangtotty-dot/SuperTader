# -*- coding: utf-8 -*-
"""有色金属「钢铁与制品」瘦身（2026-12-06，第二批第四包 A）。

70 只里真正的钢铁冶炼/特钢/管材/冶钢原料约 30 只留下；其余按东财三级行业链迁出：
  · 金属制品/精密件/五金 → 通用机械（新建三级 `基础件与工具-金属制品`）；
  · 家居/杯壶/卫浴/金属包装 → 轻工制造（家居 / 包装印刷）；
  · 钢结构工程 → 地产-基建施工；输电铁塔 → 电力-绝缘子与铁塔；
  · 铝板带 → 有色金属-工业金属-铝；汽车精密件 → 汽车。

用法：
    python stock_hunter/cleanup_steel_20261206.py            # dry-run
    python stock_hunter/cleanup_steel_20261206.py --apply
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
MARK = "steel_cleanup_20261206"
SRC = "有色金属"
NEW_L3 = "基础件与工具-金属制品"
NEW_L3_DESC = "金属制品：五金件、金属结构件、精密金属零件等金属加工制品（不含包装罐）。"

GM = "通用机械"
LIGHT = "轻工制造"
EST = "地产"
PWR = "电力"
NONF = "有色金属"
AUTO = "汽车"

MOVES = {
    # 通用机械
    "920002": (GM, "基础件与工具-轴承与传动件", "万达轴承：轴承"),
    "920082": (GM, "泵阀与流体-阀门", "方正阀门：工业阀门"),
    "002760": (GM, "基础件与工具-工具与模具", "凤形股份：磨具磨料"),
    "920238": (GM, "基础件与工具-工具与模具", "长鹰硬科：硬质合金刀具"),
    "920505": (GM, NEW_L3, "九菱科技：粉末冶金零件"),
    "920679": (GM, NEW_L3, "前进科技：金属制品"),
    "920720": (GM, NEW_L3, "吉冈精密：精密压铸件"),
    "920223": (GM, NEW_L3, "荣亿精密：精密金属件"),
    "920693": (GM, NEW_L3, "阿为特：精密金属零件"),
    "301160": (GM, NEW_L3, "翔楼新材：精密冲压带钢"),
    "300985": (GM, NEW_L3, "致远新能：车载 LNG 瓶/金属结构件"),
    "688355": (GM, NEW_L3, "明志科技：铸造装备与铸件"),
    "301137": (GM, NEW_L3, "哈焊华通：焊接材料"),
    "301268": (GM, NEW_L3, "铭利达：精密压铸结构件"),
    "002342": (GM, NEW_L3, "巨力索具：索具/金属结构"),
    "603969": (GM, NEW_L3, "银龙股份：预应力钢材"),
    "603028": (GM, NEW_L3, "赛福天：钢丝绳"),
    "600558": (GM, NEW_L3, "大西洋：焊接材料"),
    "301307": (GM, NEW_L3, "美利信：铝合金精密压铸"),
    "002722": (GM, "重型与搬运装备-重型装备", "物产金轮：纺织机械"),
    "603339": (GM, "压缩与通风-压缩机", "四方科技：制冷/换热设备"),
    "001332": (GM, "重型与搬运装备-重型装备", "锡装股份：压力容器"),
    # 轻工
    "002615": (LIGHT, "家居家具-家居", "哈尔斯：保温杯"),
    "301004": (LIGHT, "家居家具-家居", "嘉益股份：保温杯"),
    "001221": (LIGHT, "家居家具-家居", "悍高集团：家居五金"),
    "002084": (LIGHT, "家居家具-家居", "海鸥住工：卫浴制品"),
    "605268": (LIGHT, "家居家具-家居", "王力安防：门锁/定制家居"),
    "301575": (LIGHT, "家居家具-家居", "艾芬达：毛巾架/卫浴"),
    "002701": (LIGHT, "造纸包装-包装印刷", "奥瑞金：金属包装"),
    "002374": (LIGHT, "造纸包装-包装印刷", "中锐股份：金属包装"),
    "002846": (LIGHT, "造纸包装-包装印刷", "英联股份：金属包装"),
    # 地产 / 电力
    "002791": (EST, "建材与装饰-装修建材", "坚朗五金：建筑五金"),
    "002743": (EST, "基建施工-基建施工", "富煌钢构：钢结构工程"),
    "600477": (EST, "基建施工-基建施工", "杭萧钢构：钢结构工程"),
    "601096": (PWR, "电网设备-绝缘子与铁塔", "宏盛华源：输电铁塔"),
    "603577": (PWR, "电网设备-绝缘子与铁塔", "汇金通：输电铁塔"),
    # 有色 / 汽车
    "603937": (NONF, "工业金属-铝", "丽岛新材：铝板带"),
    "605158": (NONF, "工业金属-铝", "华达新材：铝板带"),
    "600615": (NONF, "工业金属-铝", "鑫源智造：铝加工"),
    "002976": (AUTO, "汽车电子与安全-电子电气与座舱", "瑞玛精密：汽车精密件"),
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
    bad = [(c, l3) for c, (_, l3, _) in MOVES.items() if l3 not in descs and l3 != NEW_L3]
    if bad:
        raise SystemExit(f"目标三级未登记：{bad[:5]}")
    audit = []
    for code, (board, l3, why) in MOVES.items():
        rec = data.get(code)
        if not isinstance(rec, dict):
            print(f"  ⚠️ 缺记录 {code}")
            continue
        slots, first, moved = [], None, False
        for i in range(1, 10):
            cat = rec.get(f"category{i}")
            if not cat:
                continue
            if first is None:
                first = cat
            cons = _split(rec.get(f"concept{i}"))
            if cat == SRC:
                # 只去掉钢铁与制品这一段，有色金属槽里若还有别的三级则保留
                keep = [x for x in cons if "钢铁与制品" not in x]
                moved = True
                if keep and any("-" in x for x in keep):
                    slots.append([cat, keep])
                continue
            slots.append([cat, cons])
        if not moved:
            print(f"  ⏭ {code} {rec.get('name')} 不在{SRC}，跳过")
            continue
        l2 = l3.split("-")[0]
        hit = [s for s in slots if s[0] == board]
        if hit:
            for x in (l2, l3):
                if x not in hit[0][1]:
                    hit[0][1].append(x)
        elif first == SRC and not slots:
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
        rs[f"{l2}|{l3}"] = f"{why}。原「钢铁与制品」系 2026-12-05 自动填充（legacy 行业名关键词映射），2026-12-06 按主业迁出。"
        new["concept_reason"] = rs
        new[MARK] = {"at": now, "from": SRC, "to": f"{board}/{l3}", "why": why}
        new["updated_at"] = now
        data[code] = new
        audit.append({"code": code, "name": rec.get("name"), "to": f"{board}/{l3}", "why": why})
    print(f"共 {len(audit)} 处；{'已写入' if args.apply else 'dry-run（加 --apply 写入）'}")
    if not args.apply:
        return
    if NEW_L3 not in descs:
        descs[NEW_L3] = NEW_L3_DESC
        DESC_FP.write_text(json.dumps(descs, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"  已登记新三级：{NEW_L3}")
    BACKUP_DIR.mkdir(exist_ok=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    bak = BACKUP_DIR / f"watchlist_concept_before_steel_{time.strftime('%Y%m%d_%H%M%S')}.json"
    shutil.copy2(WL, bak)
    tmp = WL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(WL)
    fp = OUT_DIR / "steel_cleanup_20261206.json"
    fp.write_text(json.dumps({"at": now, "changes": audit, "new_l3": NEW_L3,
                              "backup": str(bak)}, ensure_ascii=False, indent=1),
                  encoding="utf-8")
    print(f"备份 → {bak}\n审计 → {fp}")


if __name__ == "__main__":
    main()
