# -*- coding: utf-8 -*-
"""账户B 2026-12-29 09:27 盘前截图对账（owner 截图）。

口径（按既定对账套路）：
- 属账户B（东方证券-黄）；总资产 279697.05 = 可用 108901.55 + 市值 170795.50。
- 昨收 pre_close 用 12-28 收盘（日线缓存）+ 截图「当日盈亏÷股数」反推逐票对齐：
  588170 0.697 / 600089 17.90 / 600481 2.78 / 600584 48.40 /
  002261 22.52 / 002275 12.50 / 002451 5.59 / 002536 22.91。
- 变动：002536 飞龙股份 100→300 股，券商摊薄成本 31.373→25.474（加仓200股）；
  002261 拓维信息 成本 27.145→27.313（数量600不变）；清仓 601998 中信银行（1600股）。
  其余持仓数量/成本不变（588170/600089/600481/600584/002275/002451）。
- 写：save_manual 更新手动侧并同步同码 auto 的共享字段（pre_close等）；601998 手动侧删除。
  账户资金写 accounts_config。
"""
import json
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from core import holdings_repo as hr  # noqa: E402

REASON = "2026-12-29 09:27 东方证券-黄 盘前截图对账"
STATE = ROOT / "t_io" / "state"
ACC = STATE / "accounts_config.json"

# code: (qty, cost, pre_close, note)
PATCH = {
    "588170": (70500, 1.167, 0.697, "2026-12-29 09:27 东方证券-黄 盘前截图：70500 股；券商摊薄成本 1.167；市价 0.701；参考盈亏 -32871.3（-39.947%）；昨收 0.697"),
    "600089": (600, 18.592, 17.90, "2026-12-29 09:27 东方证券-黄 盘前截图：600 股；券商摊薄成本 18.592；市价 17.880；参考盈亏 -427.06（-3.829%）；昨收 17.90"),
    "600481": (3000, 3.410, 2.78, "2026-12-29 09:27 东方证券-黄 盘前截图：3000 股；券商摊薄成本 3.410；市价 2.790；参考盈亏 -1859.99（-18.182%）；昨收 2.78"),
    "600584": (1500, 56.477, 48.40, "2026-12-29 09:27 东方证券-黄 盘前截图：1500 股；券商摊薄成本 56.477；市价 48.410；参考盈亏 -12101.2（-14.284%）；昨收 48.40"),
    "002261": (600, 27.313, 22.52, "2026-12-29 09:27 东方证券-黄 盘前截图：600 股；券商摊薄成本 27.313；市价 22.500；参考盈亏 -2888.01（-17.623%）；昨收 22.52"),
    "002275": (700, 15.120, 12.50, "2026-12-29 09:27 东方证券-黄 盘前截图：700 股；券商摊薄成本 15.120；市价 12.460；参考盈亏 -1862.21（-17.594%）；昨收 12.50"),
    "002451": (100, 9.288, 5.59, "2026-12-29 09:27 东方证券-黄 盘前截图：100 股；券商摊薄成本 9.288；市价 5.580；参考盈亏 -370.76（-39.920%）；昨收 5.59"),
    "002536": (300, 25.474, 22.91, "2026-12-29 09:27 东方证券-黄 盘前截图：300 股（较 12-25 加仓 200 股）；券商摊薄成本 25.474；市价 22.940；参考盈亏 -760.35（-9.949%）；昨收 22.91"),
}
DROP = ["601998"]
ACCOUNT = {
    "total_capital": 279697.05,
    "available": 108901.55,
    "holdings_value": 170795.50,
}


def main():
    # backup
    ts = time.strftime("%Y%m%d_%H%M%S")
    for fp in (hr.MANUAL_FILE, str(ACC)):
        src = Path(fp)
        if src.exists():
            src.with_name(src.name + f".bak_20261229_reconcile").write_bytes(src.read_bytes())

    man = hr._raw_side_or_seed(hr.MANUAL_FILE, hr._MANUAL_POOLS)
    for c in DROP:
        assert c in man, f"清仓码 {c} 不在手动持仓"
    for c in PATCH:
        assert c in man, f"{c} 不在手动持仓"
    patch = {}
    for code, (qty, cost, pre, note) in PATCH.items():
        before = dict(man[code])
        e = dict(before)
        e.update({"qty": int(qty), "cost": float(cost), "pre_close": float(pre), "note": note})
        patch[code] = e
        print(code, before.get("qty"), "->", e["qty"], "| cost", before.get("cost"), "->", e["cost"],
              "| pre", before.get("pre_close"), "->", e["pre_close"])
    hr.save_manual(patch, actor="reconcile", reason=REASON)

    # drop 601998 from manual only (not in auto)
    man2 = hr._raw_side_or_seed(hr.MANUAL_FILE, hr._MANUAL_POOLS)
    before = man2.pop("601998", None)
    hr._audit_holdings_write("601998", "reconcile_drop", REASON, before, None, actor="reconcile")
    hr._atomic_write(hr.MANUAL_FILE, man2)
    print("601998 dropped (手动清仓)")

    acc = json.loads(ACC.read_text(encoding="utf-8"))
    b = acc["accounts"]["账户B"]
    b.update({
        "total_capital": ACCOUNT["total_capital"],
        "available": ACCOUNT["available"],
        "holdings_value": ACCOUNT["holdings_value"],
        "holdings": sorted(PATCH.keys()),
        "updated": "2026-12-29 09:27 东方证券-黄 盘前截图对账（持仓/成本/资金同步）",
    })
    acc["_updated"] = ("2026-12-29 09:27 账户B 按盘前截图对账（总资产 279697.05 / 可用 108901.55 / 市值 170795.50；"
                       "002536 100→300股 成本31.373→25.474、002261 成本27.145→27.313；清仓 601998 中信银行；"
                       "其余数量不变）")
    tmp = str(ACC) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(acc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ACC)
    print("accounts_config updated:", b["total_capital"], b["available"], b["holdings_value"], b["holdings"])


if __name__ == "__main__":
    main()
