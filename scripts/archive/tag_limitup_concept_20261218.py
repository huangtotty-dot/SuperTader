# -*- coding: utf-8 -*-
"""2026-12-18 涨停复盘 → 补齐选股猎手板块（owner：「查询下选股猎手板块中图片中的股票有无遗漏，如有请补充」）。

口径同 11-17/18/19/20、12-17：**只增不改**（不挪已有分类；按截图涨停原因 + 东财概念/主营交叉核对，
只补高确定性遗漏；仅叙事/概念存疑的留报告）。
· 50 只截图股票全部已在 watchlist_concept.json / 猎手打分池（无新增股票）；
· 本次补 9 只个股的遗漏板块：8 只追加新槽位，1 只在已有分类内追加二级（原概念保留在前）。

改前自动备份 watchlist_concept.json → backup/。
用法：
    python scripts/archive/tag_limitup_concept_20261218.py            # dry-run
    python scripts/archive/tag_limitup_concept_20261218.py --apply
"""
import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE / "scripts"))

from daily_recap_ingest import get_pairs, put_pairs  # noqa: E402

WL = BASE / "stock_hunter" / "watchlist_concept.json"
DESC_FP = BASE / "config" / "concept_desc.json"

# ① 新分类槽位追加（已有分类绝不挪位/不重复）
APPEND = {
    "600868": ("电力", "发电运营|发电运营-水电"),                                  # 梅雁吉祥：主营水力发电
    "002255": ("可控核聚变", "工程与业主|工程与业主-装备与配套"),                    # 海陆重工：可控核聚变/核电设备/余热锅炉
    "002005": ("大消费", "小家电|小家电-小家电"),                                  # 德豪润达：小家电+LED封装
    "300056": ("算力租赁", "跨界转型算力|跨界转型算力-制造与材料跨界"),              # 中创环保：算力租赁跨界（东财概念亦列算力租赁）
    "002609": ("AI应用", "AI企业服务|AI企业服务-行业应用"),                          # 捷顺科技：AI停车/鸿蒙通行
    "002642": ("华为产业链", "昇腾（AI芯片）|昇腾-整机与集成"),                      # 荣联科技：华为昇腾/存储集采/算力服务
    "603109": ("电力", "发电设备与工程|发电设备与工程-发电整机与辅机"),              # 神驰机电：小型发电机组
    "002163": ("光伏", "电站与应用|电站与应用-BIPV与工程"),                          # 海南发展：BIPV幕墙
}

# ② 已有分类内追加二级概念（原 concept 保留在前，只增不改）
EXTEND = {
    "002248": ("机器人", "智能装备与机床|智能装备与机床-机床"),                      # 华东数控：CNC机床/工业母机
}

# 截图核对过但按既有研究/主营证据不足，暂不追加（留报告）
SKIP_NOTE = {
    "603316": "东财误标半导体，主营园林生态（2026-12-05 地产梳理已明确）",
    "600658": "量子科技为东财噪声，2026-12-05 量子研究已剔除；主营地产",
    "603069": "免税重组：2026-10-25 大消费判词判边缘（客运为主）",
    "002682": "排水机器人/换电为题材外延，主营道路运输；暂无二级归属证据",
    "002617": "人形机器人非主营；2026-11-29 半导体审计仅保留化合物衬底",
    "002660": "机器人电源为题材外延；2026-12-17 已补电力电源槽位",
    "300078": "物联网/RFID 为题材，主营医疗信息化；现有医药/智慧医疗保留",
    "300518": "半导体激光器芯片为题材，主营互联网/电商服务",
    "000586": "电力光缆/在线监测已有光通信；未改变既有审计口径",
    "000635": "拟购宝丰光伏为公告事项，未比现有化工标签更确定",
    "002565": "太空算力为题材，主营环保纸/航天材料",
    "603360": "半导体设备槽已有；混合键合未列入芯慧联已核实业务",
    "000888": "东财概念含冰雪经济，但 2026-11-09 已从该股删除过冰雪标签，未自动恢复；需 owner 确认",
}


def _load_desc():
    try:
        return json.loads(DESC_FP.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _token_descriptions(tokens, existing, descs):
    out = {}
    for tok in tokens:
        tok = str(tok).strip()
        if not tok or tok in existing:
            continue
        v = descs.get(tok)
        if not v:
            # 从现有 watchlist 里找同名 token 的描述
            v = existing.get(tok)
        if v:
            out[tok] = v
    return out


def _merge_desc(wl, rec, tokens, descs):
    d = rec.setdefault("concept_desc", {})
    for tok in tokens:
        tok = str(tok).strip()
        if not tok or tok in d:
            continue
        v = descs.get(tok)
        if not v:
            for other in wl.values():
                if isinstance(other, dict):
                    v = (other.get("concept_desc") or {}).get(tok)
                    if v:
                        break
        if v:
            d[tok] = v
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    wl = json.loads(WL.read_text(encoding="utf-8"))
    descs = _load_desc()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log = []

    for code, (cat, con) in APPEND.items():
        e = wl.get(code)
        if not isinstance(e, dict):
            log.append(f"跳过 {code}：不在 watchlist")
            continue
        pairs = get_pairs(e)
        if any(c == cat for c, _ in pairs):
            log.append(f"跳过 {code}：已有 {cat} 分类（只增不改）")
            continue
        if not args.apply:
            log.append(f"[plan] {code} {e.get('name')}：追加 {cat}/「{con}」")
            continue
        # put_pairs 会更新 updated_at 为当前时间；先保留原槽位顺序
        put_pairs(e, pairs + [(cat, con)])
        e["updated_at"] = now
        _merge_desc(wl, e, con.split("|"), descs)
        e.setdefault("concept_reason", {})[f"{cat}:{con}"] = "2026-12-18 涨停复盘/主营核对补齐（只增不改）"
        old_tag = str(e.get("limitup_tag_20261218") or "").strip()
        tag = f"{cat}/「{con}」"
        e["limitup_tag_20261218"] = (old_tag + "；" + tag).strip("；") if old_tag else tag
        log.append(f"{code} {e.get('name')}：追加 {cat}/「{con}」")

    for code, (cat, add_con) in EXTEND.items():
        e = wl.get(code)
        if not isinstance(e, dict):
            log.append(f"跳过 {code}：不在 watchlist")
            continue
        pairs = get_pairs(e)
        hit = [i for i, (c, p) in enumerate(pairs) if c == cat]
        if not hit:
            log.append(f"跳过 {code}：没有 {cat} 分类（改走 APPEND）")
            continue
        i = hit[0]
        old_con = pairs[i][1] or ""
        old_tokens = [x.strip() for x in old_con.split("|") if x.strip()]
        add_tokens = [x.strip() for x in add_con.split("|") if x.strip()]
        new_tokens = [x for x in add_tokens if x not in old_tokens]
        if not new_tokens:
            log.append(f"跳过 {code}：{cat} 已包含该概念")
            continue
        if not args.apply:
            log.append(f"[plan] {code} {e.get('name')}：{cat} 追加概念 {'|'.join(new_tokens)}")
            continue
        pairs[i] = (cat, "|".join(old_tokens + new_tokens))
        put_pairs(e, pairs)
        e["updated_at"] = now
        _merge_desc(wl, e, new_tokens, descs)
        e.setdefault("concept_reason", {})[f"{cat}:{add_con}"] = "2026-12-18 涨停复盘/主营核对补齐（只增不改）"
        old_tag = str(e.get("limitup_tag_20261218") or "").strip()
        tag = f"{cat}/「{add_con}」"
        e["limitup_tag_20261218"] = (old_tag + "；" + tag).strip("；") if old_tag else tag
        log.append(f"{code} {e.get('name')}：{cat} 追加概念 {add_con}")

    print("\n".join(log))
    if not args.apply:
        print("\n[dry-run] 加 --apply 写入")
        return
    wl["updated_at"] = now
    bak = BASE / "backup" / f"watchlist_concept_before_limitup_tag_{datetime.now():%Y%m%d_%H%M%S}.json"
    bak.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(WL, bak)
    WL.write_text(json.dumps(wl, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[backup] {bak}")


if __name__ == "__main__":
    main()
