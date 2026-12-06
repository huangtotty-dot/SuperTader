# -*- coding: utf-8 -*-
"""自动填充错挂普查报告（2026-12-06）。

读 `audit_autofill_boards_20261206.py` 的产出（东财三级行业链 × 当前槽位），输出：
  1. **板块级冲突**：东财一级行业指向的板块 ≠ 当前主板块（例：家用电器→现挂电力）；
  2. **窄类目默认落地**：同一 (东财一级, 二/三级) 全落到同一个三级，且该三级明显窄于行业；
  3. 可复制的分组清单（`--dump` 输出 JSON），供后续批量迁移脚本使用。

只看不改 watchlist。

用法：
    python stock_hunter/report_autofill_mismatch_20261206.py
    python stock_hunter/report_autofill_mismatch_20261206.py --dump out.json
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "t_io" / "validation" / "unclassified" / "autofill_boards_audit_20261206.json"

# 东财一级行业 → 本项目可能的主板块（命中任一即视为板块级无冲突）
EM_L1_BOARDS = {
    "汽车": {"汽车"},
    "家用电器": {"大消费", "消费电子"},
    "电池": {"电池", "电力"},
    "有色金属": {"有色金属"},
    "钢铁": {"有色金属"},
    "煤炭": {"煤炭", "化工"},
    "石油石化": {"石油", "化工"},
    "基础化工": {"化工", "大农业", "有机硅", "煤化工", "石油"},
    "电子": {"消费电子", "半导体", "PCB", "光通信", "AI应用", "机器人", "电力", "军工"},
    "计算机": {"AI应用", "云计算", "数据要素", "网络安全", "算力租赁", "消费电子"},
    "通信": {"光通信", "云计算", "算力租赁", "华为产业链", "AI应用"},
    "传媒": {"AI应用", "大消费", "商业航天"},
    "医药生物": {"医药", "中药", "创新药"},
    "电力设备": {"电力", "光伏", "电池", "机器人", "可控核聚变"},
    "机械设备": {"机器人", "通用机械", "电力", "光伏", "电池", "半导体"},
    "国防军工": {"军工", "商业航天", "低空经济", "可控核聚变"},
    "环保": {"环保与公用", "电力"},
    "公用事业": {"电力", "环保与公用"},
    "建筑装饰": {"地产", "基建施工"},
    "建筑材料": {"地产", "化工"},
    "房地产": {"地产"},
    "交通运输": {"交运物流", "环保与公用"},
    "食品饮料": {"大消费"},
    "农林牧渔": {"大农业", "大消费"},
    "纺织服饰": {"大消费"},
    "轻工制造": {"轻工制造", "大消费", "有色金属"},
    "商贸零售": {"大消费"},
    "社会服务": {"大消费", "专业服务"},
    "美容护理": {"大消费"},
    "银行": {"金融"},
    "非银金融": {"金融"},
    "综合": {"大消费", "专业服务", "央企"},
}


def chain3(e):
    """em[0]=一级；其余按出现顺序取两级（EM 偶有 Ⅱ/Ⅲ 倒置，不影响集合）。"""
    return e[0] if e else "", " / ".join(e[1:3])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump")
    args = ap.parse_args()
    d = json.loads(AUDIT.read_text(encoding="utf-8"))
    rows = d["rows"]
    print(f"样本 {len(rows)} 只（空 EM {len(d.get('empty') or [])} 只）")

    conf = Counter()
    grp = defaultdict(list)
    for r in rows:
        em = r.get("em") or []
        if not em:
            continue
        l1, sub = chain3(em)
        board = (r["cur"] or "/").split("/")[0]
        grp[(l1, sub, board, (r["cur"] or "/").split("/")[-1])].append(
            (r["code"], r["name"]))
        if l1 in EM_L1_BOARDS and board not in EM_L1_BOARDS[l1]:
            conf[(l1, board)] += 1

    print("\n== 板块级冲突（东财一级 → 现主板块）==")
    for (l1, board), n in conf.most_common(40):
        print(f"  {n:4d}  {l1} → {board}")
    print(f"  合计 {sum(conf.values())}")

    print("\n== 高同质组（同 东财链 + 同当前三级，按人数降序，top 60）==")
    for (l1, sub, board, l3), lst in sorted(grp.items(), key=lambda kv: -len(kv[1]))[:60]:
        print(f"  {len(lst):3d}  [{l1} | {sub}]  现: {board}/{l3}  "
              f"例: {', '.join(n for _, n in lst[:6])}")

    if args.dump:
        out = {f"{l1}|{sub}|{board}|{l3}": [(c, n) for c, n in v]
               for (l1, sub, board, l3), v in grp.items()}
        Path(args.dump).write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
        print(f"\n分组已导出 {args.dump}")


if __name__ == "__main__":
    main()
