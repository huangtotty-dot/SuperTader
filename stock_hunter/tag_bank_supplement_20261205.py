# -*- coding: utf-8 -*-
"""银行板块全A补充 + 四级分组（2026-12-05）。

背景：owner 看金融板块截图「银行股明显数量太少，请继续查询进行补充」——
当时银行只有 4 只（青农商行/西安银行/中国银行/中信银行），而 A 股上市银行共 **42 只**。

来源与核对（两条独立证据）：
  · 东财 F10 `f127` 行业：42 个候选逐一返回「银行Ⅱ」（`--verify` 会重跑并落证据
    `t_io/validation/bank/em_banks_20261205.json`）；
  · 新浪 `hs_a` 全量 5581 只按名称含「银行/农商行/城商行」扫出 41 只，
    余下 1 只是 `002839 张家港行`（名称不含「银行」），并集恰好 42 只 —— 没有漏网的。

分组（沿用 2026-12-05 金融板块的二级体系，把原来粗的两组拆成四组）：
  银行（42）
    国有大型银行 6 ：工/建/农/中/交/邮储
    股份制银行   9 ：招商/兴业/浦发/中信/民生/光大/华夏/平安/浙商
    城商行      17 ：北京/杭州/宁波/江苏/上海/南京/成都/长沙/青岛/齐鲁/西安/郑州/重庆/
                    贵阳/厦门/兰州/苏州
    农商行      10 ：渝农商/青农商/无锡/紫金/常熟/张家港/苏农/江阴/瑞丰/沪农商
  原三级「国有与股份制银行」「城农商行」两条退场（4 只老成员改挂新三级）。

规则（只增不改）：只动**金融槽**；没有金融槽的追加一个槽（不挤占既有板块、主板块不动）；
其它板块槽位、主板块、legacy 镜像一律不碰。

用法：
    python stock_hunter/tag_bank_supplement_20261205.py            # dry-run
    python stock_hunter/tag_bank_supplement_20261205.py --apply
    python stock_hunter/tag_bank_supplement_20261205.py --verify   # 只重跑东财核对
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
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
EVIDENCE = ROOT / "t_io" / "validation" / "bank" / "em_banks_20261205.json"
BACKUP_DIR = ROOT / "tmp"
DATE = "20261205"

L2 = "银行"

GROUPS = OrderedDict([
    ("国有大型银行", "601398,601939,601288,601988,601328,601658"),
    ("股份制银行", "600036,601166,600000,601998,600016,601818,600015,000001,601916"),
    ("城商行", "601169,600926,002142,600919,601229,601009,601838,601577,002948,"
              "601665,600928,002936,601963,601997,601187,001227,002966"),
    ("农商行", "601077,002958,600908,601860,601128,002839,603323,002807,601528,601825"),
])

DESCS = {
    L2: "银行：国有大型银行、股份制银行、城商行与农商行（A 股上市银行共 42 只）。",
    f"{L2}-国有大型银行": "国有大型银行：工商银行、建设银行、农业银行、中国银行、交通银行、"
                    "邮储银行（六大国有控股银行，网点与负债成本优势）。",
    f"{L2}-股份制银行": "全国性股份制银行：招商、兴业、浦发、中信、民生、光大、华夏、平安、"
                    "浙商（全国展业、零售与同业特色各异）。",
    f"{L2}-城商行": "城市商业银行：以城市命名的区域性银行（北京/上海/江苏/宁波/杭州/成都/"
                  "长沙/青岛/齐鲁/西安/郑州/重庆/贵阳/厦门/兰州/苏州/南京），区域信贷与"
                  "地方政务资源为主。",
    f"{L2}-农商行": "农村商业银行：由农信社改制而来（渝农商/沪农商/青农商/无锡/常熟/紫金/"
                  "张家港/苏农/江阴/瑞丰），县域小微与零售业务为主。",
}

# 原金融板块里的两个粗三级 → 本次新三级（记录内 concept_desc 旧键一并清理）
OLD_L3 = {"银行-国有与股份制银行", "银行-城农商行"}


def csv_codes(s):
    return [x.strip() for x in str(s).split(",") if x.strip()]


def all_codes():
    return [c for cs in GROUPS.values() for c in csv_codes(cs)]


def verify_em():
    """东财 F10 f127 逐只核对 → 落证据 JSON。返回 {code: [name, 行业]}。"""
    from core.market_data.http_pool import pooled_get
    H = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
    out, bad = OrderedDict(), []
    for c in all_codes():
        sec = ("1." if c.startswith("6") else "0.") + c
        try:
            d = json.loads(pooled_get("push2.eastmoney.com",
                                      f"/api/qt/stock/get?secid={sec}&fields=f57,f58,f127",
                                      8, H, encoding="utf-8"))
            dd = d.get("data") or {}
            out[c] = [dd.get("f58") or "", dd.get("f127") or ""]
            if not str(out[c][1]).startswith("银行"):
                bad.append((c, out[c]))
        except Exception as e:  # noqa: BLE001
            bad.append((c, f"{type(e).__name__}: {e}"))
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps({"checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "source": "eastmoney F10 f127", "banks": out},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[evidence] {EVIDENCE}  ({len(out)} 只，异常 {len(bad)})")
    for b in bad:
        print("  ⚠", b)
    return out, bad


def build_plan(data):
    plan = OrderedDict()
    for l3, cs in GROUPS.items():
        for code in csv_codes(cs):
            rec = data.get(code)
            if not isinstance(rec, dict):
                raise RuntimeError(f"{code} 不在 watchlist")
            plan[code] = (l3, f"{L2}|{L2}-{l3}")
    return plan


def fin_slots(rec):
    return [i for i in range(1, 10)
            if str(rec.get(f"category{i}") or "").strip() == "金融"]


def next_slot(rec):
    used = [i for i in range(1, 10) if str(rec.get(f"category{i}") or "").strip()]
    return max(used) + 1 if used else 1


def apply_plan(data, plan, dry=True):
    audit = []
    for code, (l3, concept) in plan.items():
        rec = data[code]
        name = str(rec.get("name") or "")
        slots = fin_slots(rec)
        added = False
        if slots:
            slot = slots[0]
        else:
            slot = next_slot(rec)
            if slot > 9:
                raise RuntimeError(f"{code} 槽位已满")
            rec[f"category{slot}"] = "金融"
            added = True
        rec[f"concept{slot}"] = concept

        desc = rec.get("concept_desc")
        if not isinstance(desc, dict):
            desc = {}
            rec["concept_desc"] = desc
        for old in list(desc):
            if old in OLD_L3:
                desc.pop(old, None)
        for piece in (L2, f"{L2}-{l3}"):
            desc[piece] = DESCS[piece]

        reasons = rec.get("concept_reason")
        if not isinstance(reasons, dict):
            reasons = {}
            rec["concept_reason"] = reasons
        reasons[f"{L2}-{l3}"] = f"{name}：主营银行业务（{l3}）。"

        rec[f"bank_supplement_{DATE}"] = f"{L2}-{l3}"
        rec["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        audit.append({"code": code, "name": name, "slot": slot, "category": "金融",
                      "concept": concept, "slot_added": added,
                      "had_fin_slot": bool(slots)})
    if not dry:
        BACKUP_DIR.mkdir(exist_ok=True)
        bak = BACKUP_DIR / f"bank_supplement_backup_{DATE}_{time.strftime('%H%M%S')}.json"
        shutil.copy2(WL, bak)
        tmp = WL.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, WL)
        print(f"[backup] {bak}")
    return audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify", action="store_true", help="只用东财 F10 重跑行业核对")
    args = ap.parse_args()

    if args.verify:
        verify_em()
        return

    data = json.loads(WL.read_text(encoding="utf-8"))
    plan = build_plan(data)
    print(f"计划 {len(plan)} 只银行：")
    for l3, cs in GROUPS.items():
        print(f"  {l3:8s} {len(csv_codes(cs)):2d}  " + "、".join(
            f"{data[c].get('name')}" for c in csv_codes(cs)))
    # 主板块影响：只统计“原来没有编号槽位”的票（它们的主板块会从无到 金融）
    new_primary = [c for c in plan
                   if not any(str(data[c].get(f"category{i}") or "").strip()
                              for i in range(1, 10))]
    print(f"原本无任何编号槽位（本次主板块 → 金融）{len(new_primary)} 只")
    audit = apply_plan(data, plan, dry=not args.apply)
    by = Counter(a["concept"] for a in audit)
    out = ROOT / "t_io" / "validation" / "bank" / f"bank_supplement_audit_{DATE}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(audit, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[audit] {out} ({len(audit)} 条)：{dict(by)}")
    if not args.apply:
        print("dry-run：未写文件。加 --apply 落盘。")


if __name__ == "__main__":
    main()
