# -*- coding: utf-8 -*-
"""账户B 2026-12-08 盘中截图对账（owner 10:42 截图）。

口径（按既定对账套路）
- 属账户B（东方证券-黄）；只写手动侧 holdings_manual.json + accounts_config，auto 侧仅同步共享字段。
- 昨收 pre_close = 12-07 收盘（日线缓存）：588170 .773 / 600089 18.06 / 600481 3.10 /
  600584 56.86 / 002261 33.00 / 002275 12.91 / 002451 5.88。
- 成本照抄券商摊薄口径；数量照抄截图。
- 清仓：603667 五洲新春（400 股）、000596 古井贡酒（200 股）→ 手动侧 DROP。
- 新买：002261 拓维信息 600 股（auto 池已有该码 ⇒ pool=both）。
- 账户资金：总资产 304778.98 / 可用 113820.98 / 市值 190958.00
  （券商口径 总资产=市值+可用；冻结 37683.28 为当日未结算买单，对应股份已计入市值）。
"""
import json
import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core import holdings_repo as hr  # noqa: E402

REASON = "账户B盘中截图对账 2026-12-08"
STATE = os.path.join(ROOT, "t_io", "state")
ACC = os.path.join(STATE, "accounts_config.json")
AUTO = hr.AUTO_FILE

# code: (qty, cost, pre_close, note)
PATCH = {
    "588170": (40500, 1.363, 0.773, "2026-12-08 截图：40500 股（加仓 20000）；券商摊薄成本 1.363；昨收 12-07 0.773"),
    "600089": (600, 18.454, 18.06, "2026-12-08 截图：600 股；券商摊薄成本 18.454；昨收 12-07 18.06"),
    "600481": (1500, 3.647, 3.10, "2026-12-08 截图：1500 股；券商摊薄成本 3.647；昨收 12-07 3.10"),
    "600584": (2000, 57.983, 56.86, "2026-12-08 截图：2000 股（加仓 1500，其中今日买入 500 冻结）；券商摊薄成本 57.983；昨收 12-07 56.86"),
    "002275": (700, 14.913, 12.91, "2026-12-08 截图：700 股；cost 14.913；昨收 12-07 12.91"),
    "002451": (100, 9.288, 5.88, "2026-12-08 截图：100 股；cost 9.288；昨收 12-07 5.88"),
}
NEW = {
    "002261": {"name": "拓维信息", "gm_symbol": "SZSE.002261", "type": "stock",
               "qty": 600, "cost": 32.197, "pre_close": 33.00, "base": 0,
               "note": "2026-12-08 截图：新买 600 股（今日买入 300 冻结）；券商成本 32.197；昨收 12-07 33.00（auto 池已有该码 ⇒ pool=both）"},
}
DROP = ["603667", "000596"]
ACCOUNT = {
    "total_capital": 304778.98,
    "available": 113820.98,
    "holdings_value": 190958.00,
}


def main():
    man = hr._raw_side_or_seed(hr.MANUAL_FILE, hr._MANUAL_POOLS)
    auto = hr._raw_side_or_seed(AUTO, hr._AUTO_POOLS)
    auto_codes = {c for c in auto if hr._is_entry(c, auto[c])}

    before_all = {c: dict(v) for c, v in man.items() if hr._is_entry(c, v)}
    for c in list(PATCH) + list(NEW):
        assert c not in DROP
    for c in DROP:
        assert c in man, f"清仓码 {c} 不在手动持仓"
    for c in NEW:
        assert c in auto_codes, f"新买码 {c} 不在 auto 池（pool 归属需人工确认）"

    for code, (qty, cost, pre, note) in PATCH.items():
        before = dict(man.get(code) or {})
        assert before, f"{code} 不在手动持仓"
        e = dict(before)
        e.update({"qty": int(qty), "cost": float(cost), "pre_close": float(pre),
                  "pool": "both" if code in auto_codes else "manual", "note": note})
        man[code] = e
        hr._audit_holdings_write(code, "reconcile", REASON, before, e, actor="reconcile")
        print(code, before.get("qty"), "->", e["qty"], "| cost", before.get("cost"), "->", e["cost"],
              "| pre", before.get("pre_close"), "->", e["pre_close"], "| pool", e["pool"])

    for code, entry in NEW.items():
        before = dict(man.get(code) or {})
        e = dict(entry)
        e["pool"] = "both"
        man[code] = e
        hr._audit_holdings_write(code, "reconcile", REASON, before, e, actor="reconcile")
        print(code, "(new)", e["qty"], e["cost"], e["pre_close"], "| pool", e["pool"])

    for code in DROP:
        before = man.pop(code, None)
        hr._audit_holdings_write(code, "reconcile", REASON, before, None, actor="reconcile")
        print(code, "(drop)", (before or {}).get("qty"))

    hr._atomic_write(hr.MANUAL_FILE, man)

    # ── auto 侧：共享字段同步（守卫要求 both 两份 pool/pre_close/base/身份一致）──
    touched = False
    for code in sorted(set(PATCH) | set(NEW)):
        if code not in auto_codes:
            continue
        m = man[code]
        a = dict(auto[code])
        before = dict(a)
        a.update({"pool": "both", "name": m["name"], "gm_symbol": m["gm_symbol"],
                  "type": m["type"], "pre_close": m["pre_close"], "base": m.get("base", 0)})
        if a != before:
            auto[code] = a
            touched = True
            hr._audit_holdings_write(code, "reconcile-shared", REASON, before, a, actor="reconcile")
            print(code, "auto-side shared sync", {k: (before.get(k), a.get(k)) for k in ("pool", "pre_close")})
    if touched:
        hr._atomic_write(AUTO, auto)

    # watchlist 池归属镜像（P3-2 池分管自愈）
    if "002261" in auto_codes:
        hr.sync_watchlist_pool("002261", "both")

    acc = json.load(open(ACC, encoding="utf-8"))
    b = acc["accounts"]["账户B"]
    b.update({
        "total_capital": ACCOUNT["total_capital"],
        "available": ACCOUNT["available"],
        "holdings_value": ACCOUNT["holdings_value"],
        "holdings": sorted(list(PATCH) + list(NEW)),
        "updated": "2026-12-08 盘中截图对账",
    })
    acc["_updated"] = (f"{time.strftime('%Y-%m-%d %H:%M')} 账户B 按 2026-12-08 盘中截图对账"
                       "（总资产 304778.98 / 可用 113820.98 / 市值 190958.00；清仓 603667/000596，"
                       "新买 002261）")
    tmp = ACC + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(acc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ACC)
    print("accounts_config updated:", b["total_capital"], b["available"], b["holdings_value"])
    print("done")


if __name__ == "__main__":
    main()
