# -*- coding: utf-8 -*-
"""账户B 2026-12-04 收盘截图对账（owner 2026-12-05 提供截图）。

口径（按既定对账套路）
- 属账户B（东方证券-黄）；只写手动侧 holdings_manual.json，不动 auto 侧。
- 昨收 pre_close = 12-03 收盘（日线缓存 + 腾讯快照 pre_close 双源一致）：
  588170 .807 / 600089 18.32 / 600481 3.31 / 600584 60.90 /
  603667 53.22 / 000596 108.50 / 002275 13.23 / 002451 6.20
- 成本照抄券商摊薄口径；数量照抄截图。
- 账户资金：总资产 305274.45 / 可用 191881.45 / 市值 113393.00。
- 600584 长电科技为本次新增持仓（auto 侧已有 pool='auto' 的零股记录，只补手动侧）。
"""
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core import holdings_repo as hr  # noqa: E402

REASON = "账户B截图对账 2026-12-04"
STATE = os.path.join(ROOT, "t_io", "state")
ACC = os.path.join(STATE, "accounts_config.json")

# code: (qty, cost, pre_close, note)
PATCH = {
    "588170": (20500, 1.928, 0.807, "2026-12-04 截图：20500 股；券商摊薄成本 1.928；昨收 12-03 0.807"),
    "600089": (600, 18.308, 18.32, "2026-12-04 截图：600 股；cost 18.308；昨收 12-03 18.32"),
    "600481": (1500, 3.648, 3.31, "2026-12-04 截图：1500 股；cost 3.648；昨收 12-03 3.31"),
    "603667": (400, 43.343, 53.22, "2026-12-04 截图：400 股；券商摊薄成本 43.343；昨收 12-03 53.22"),
    "000596": (200, 103.084, 108.50, "2026-12-04 截图：200 股；cost 103.084；昨收 12-03 108.50"),
    "002275": (700, 14.913, 13.23, "2026-12-04 截图：700 股；cost 14.913；昨收 12-03 13.23"),
    "002451": (100, 9.288, 6.20, "2026-12-04 截图：100 股；cost 9.288；昨收 12-03 6.20"),
}
NEW = {
    "600584": {"name": "长电科技", "gm_symbol": "SHSE.600584", "type": "stock",
               "pool": "both", "qty": 500, "cost": 60.521, "pre_close": 60.90, "base": 0,
               "note": "2026-12-04 截图：新买 500 股@60.521；昨收 12-03 60.90（auto 侧有零股记录，pool 按成员关系=both）"},
}


def main():
    raw = hr._raw_side_or_seed(hr.MANUAL_FILE, hr._MANUAL_POOLS)
    for code, (qty, cost, pre, note) in PATCH.items():
        before = dict(raw.get(code) or {})
        e = dict(before)
        e.update({"qty": int(qty), "cost": float(cost), "pre_close": float(pre), "note": note})
        raw[code] = e
        hr._audit_holdings_write(code, "reconcile", REASON, before, e, actor="reconcile")
        print(code, before.get("qty"), "->", e["qty"], "| cost", before.get("cost"), "->", e["cost"],
              "| pre", before.get("pre_close"), "->", e["pre_close"])
    for code, entry in NEW.items():
        before = dict(raw.get(code) or {})
        e = dict(entry)
        raw[code] = e
        hr._audit_holdings_write(code, "reconcile", REASON, before, e, actor="reconcile")
        print(code, "(new)", e["qty"], e["cost"], e["pre_close"])
    hr._atomic_write(hr.MANUAL_FILE, raw)

    acc = json.load(open(ACC, encoding="utf-8"))
    b = acc["accounts"]["账户B"]
    b.update({
        "total_capital": 305274.45,
        "available": 191881.45,
        "holdings_value": 113393.00,
        "holdings": ["588170", "600089", "600481", "600584", "603667", "000596", "002275", "002451"],
        "updated": "2026-12-04 收盘截图对账",
    })
    acc["_updated"] = f"{time.strftime('%Y-%m-%d %H:%M')} 账户B 按 2026-12-04 收盘截图对账（总资产 305274.45 / 可用 191881.45）"
    tmp = ACC + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(acc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ACC)
    print("accounts_config updated:", b["total_capital"], b["available"], b["holdings_value"])
    print("done")


if __name__ == "__main__":
    main()
