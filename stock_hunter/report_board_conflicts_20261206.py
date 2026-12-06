# -*- coding: utf-8 -*-
"""板块级错挂普查：东财二/三级行业 → 应有板块 vs 现板块（2026-12-06）。

只覆盖 2026-12-05 `unclassified_fill` 自动填充的 2117 只（东财行业链已缓存
`t_io/cache/em_boards_20261206.json`）。规则按东财**三级/二级行业名**判定"应有板块"，
再与当前主板块比对；不是语义完备的分类器，只用来把"明显串板"的簇找出来。

用法：
    python stock_hunter/report_board_conflicts_20261206.py
    python stock_hunter/report_board_conflicts_20261206.py --dump out.json
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
WL = ROOT / "stock_hunter" / "watchlist_concept.json"
CACHE = ROOT / "t_io" / "cache" / "em_boards_20261206.json"

# (关键词, 应有板块, 说明)；按顺序首个命中生效，越具体越靠前
RULES = [
    ("轨交设备", "通用机械", "轨交装备（需新增三级）"),
    ("摩托车", "汽车", "两轮车/摩托"),
    ("照明设备", "消费电子", "LED/照明"),
    ("光学光电子", "消费电子", "光学/显示"),
    ("面板", "消费电子", "面板"),
    ("消费电子", "消费电子", ""),
    ("元件", "消费电子", "被动元件"),
    ("印制电路板", "PCB", ""),
    ("半导体", "半导体", ""),
    ("电池", "电池", ""),
    ("锂电池", "电池", ""),
    ("光伏", "光伏", ""),
    ("风电设备", "电力", ""),
    ("电网设备", "电力", ""),
    ("电气机械", "电力", ""),
    ("家用电器", "大消费", "家电"),
    ("食品", "大消费", ""),
    ("饮料", "大消费", ""),
    ("白酒", "大消费", ""),
    ("纺织", "大消费", ""),
    ("服装", "大消费", ""),
    ("家居", "轻工制造", ""),
    ("家具", "轻工制造", ""),
    ("造纸", "轻工制造", ""),
    ("包装印刷", "轻工制造", ""),
    ("环保", "环保与公用", ""),
    ("水务", "环保与公用", ""),
    ("燃气", "环保与公用", ""),
    ("农用机械", "大农业", ""),
    ("养殖", "大农业", ""),
    ("种植", "大农业", ""),
    ("饲料", "大农业", ""),
    ("医疗器械", "医药", ""),
    ("医疗服务", "医药", ""),
    ("化学制药", "医药", ""),
    ("生物制品", "医药", ""),
    ("软件开发", "AI应用", ""),
    ("IT服务", "AI应用", ""),
    ("计算机设备", "AI应用", ""),
    ("互联网", "AI应用", ""),
    ("通信设备", "光通信", ""),
    ("军工", "军工", ""),
    ("航空装备", "军工", ""),
    ("航天", "军工", ""),
    ("船舶", "军工", ""),
    ("地面兵装", "军工", ""),
    ("汽车零部件", "汽车", ""),
    ("汽车整车", "汽车", ""),
    ("乘用车", "汽车", ""),
    ("商用载货", "汽车", ""),
    ("工程机械", "通用机械", ""),
    ("专用设备", "通用机械", ""),
    ("通用设备", "通用机械", ""),
    ("自动化设备", "机器人", ""),
    ("化学", "化工", ""),
    ("橡胶", "化工", ""),
    ("塑料", "化工", ""),
    ("金属", "有色金属", ""),
    ("钢铁", "有色金属", ""),
    ("煤炭", "煤炭", ""),
    ("石油", "石油", ""),
    ("天然气", "石油", ""),
    ("房地产", "地产", ""),
    ("建筑", "地产", ""),
    ("基建", "地产", ""),
    ("银行", "金融", ""),
    ("证券", "金融", ""),
    ("保险", "金融", ""),
    ("物流", "交运物流", ""),
    ("航运", "交运物流", ""),
    ("铁路公路", "交运物流", ""),
    ("航空机场", "交运物流", ""),
    ("传媒", "AI应用", ""),
    ("游戏", "AI应用", ""),
    ("软件", "AI应用", ""),
]


def expected(chain):
    joined = " ".join(chain[:3])
    for kw, board, note in RULES:
        if kw in joined:
            return board, note
    return None, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump")
    args = ap.parse_args()
    wl = json.loads(WL.read_text(encoding="utf-8"))
    cache = json.loads(CACHE.read_text(encoding="utf-8"))
    conf = Counter()
    groups = defaultdict(list)
    unknown = Counter()
    for c, r in wl.items():
        if not isinstance(r, dict) or not r.get("unclassified_fill_20261205"):
            continue
        chain = cache.get(c) or []
        if not chain:
            unknown["(无EM)"] += 1
            continue
        exp, note = expected(chain)
        if not exp:
            unknown[" ".join(chain[:3])] += 1
            continue
        cur = r.get("category1") or ""
        if exp != cur:
            conf[(exp, cur, note)] += 1
            groups[(exp, cur)].append((c, r.get("name"), " ".join(chain[:3])))
    print(f"规则可判 {sum(conf.values())+sum(1 for _ in [])} 只冲突；未覆盖 {sum(unknown.values())}")
    print("\n== 板块级冲突（应有 → 现）==")
    for (exp, cur, note), n in conf.most_common(40):
        ex = groups[(exp, cur)][:8]
        print(f"  {n:4d}  {exp:6s} ← 现 {cur:8s} {note}  例: "
              + ", ".join(x[1] for x in ex))
    print("\n== 规则未覆盖的 EM 行业（top 20）==")
    for k, v in unknown.most_common(20):
        print(f"  {v:4d} {k}")
    if args.dump:
        out = {f"{e}|{c}": v for (e, c), v in groups.items()}
        Path(args.dump).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n已导出 {args.dump}")


if __name__ == "__main__":
    main()
