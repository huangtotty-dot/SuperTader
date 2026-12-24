# -*- coding: utf-8 -*-
"""持仓截图对账 · 单一入口（2026-12-16 owner：上传持仓图后持仓股与「回本需涨」要同步更新）。

把一张券商持仓截图解析成一份 snapshot JSON（code/qty/cost/price/pnl 等），本脚本**一次写齐**：
  1) `t_io/state/holdings_manual.json`（经 holdings_repo.save_manual，含 auto 共享字段同步 + 审计）
  2) `t_io/state/holdings_daily_{date}.json`（当日持仓快照 + summary）
  3) `t_io/state/accounts_config.json`（账户总资产/可用/市值/持仓列表）

写完后 GUI 的 `state_revision` 会因 holdings_manual 变化自动触发：
  · 手动盘盈亏「逐股明细」重拉（pos_qty/pos_cost/券商口径/回本需涨同步）
  · 「持仓股」体检表后端缓存按 holdings 指纹作废并重算
无需重启 GUI。

snapshot JSON 示例（可放任意临时路径；只传本次截图里的持仓）：
{
  "date": "2026-12-16",
  "account": "账户B",
  "source": "GM A股 21:07 截图",
  "account_summary": {
    "total_capital": 301932.02, "available": 86715.52, "holdings_value": 215216.50
  },
  "holdings": [
    {"code": "588170", "name": "科创半导体ETF华夏", "qty": 120500, "cost": 1.024,
     "price": 0.815, "pre_close": 0.818, "pnl_amt": -25119.05, "pnl_pct": -20.371,
     "buy_today": 40000, "sell_today": 40000},
    ...
  ]
}

用法：
    python scripts/ops/apply_holdings_snapshot.py --snapshot <snap.json>
    python scripts/ops/apply_holdings_snapshot.py --snapshot <snap.json> --dry-run
    python scripts/ops/apply_holdings_snapshot.py --snapshot <snap.json> --replace
`--replace`：截图里没有、但 holdings_manual 里还有的手动持仓 → 视为清仓从手动文件移除
（默认只提示并保留，防止截了一半的图误删）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from core import holdings_repo as hr  # noqa: E402

STATE = os.path.join(_ROOT, "t_io", "state")
ACC = os.path.join(STATE, "accounts_config.json")


def _atomic_json(path: str, data) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _norm_code(c) -> str:
    c = str(c or "").strip().split(".")[-1]
    return c.zfill(6) if c.isdigit() else c


def _holding_row(h: dict) -> dict:
    code = _norm_code(h.get("code"))
    if not code:
        raise ValueError("持仓条目缺 code")
    qty = int(float(h.get("qty") or 0))
    cost = float(h.get("cost") or 0)
    price = float(h.get("price") or 0)
    if cost <= 0:
        raise ValueError(f"{code}: cost 必须 >0")
    if qty < 0:
        raise ValueError(f"{code}: qty 不能为负")
    pre = h.get("pre_close")
    pre = float(pre) if pre not in (None, "") else None
    pnl_amt = h.get("pnl_amt")
    pnl_pct = h.get("pnl_pct")
    if pnl_amt in (None, "") and qty and price:
        pnl_amt = round((price - cost) * qty, 2)
    if pnl_pct in (None, "") and cost and price:
        pnl_pct = round((price / cost - 1) * 100, 3)
    return {
        "code": code,
        "name": str(h.get("name") or ""),
        "qty": qty, "cost": round(cost, 4),
        "price": round(price, 3) if price else None,
        "pre_close": round(pre, 3) if pre is not None else None,
        "pnl_amt": float(pnl_amt) if pnl_amt not in (None, "") else None,
        "pnl_pct": float(pnl_pct) if pnl_pct not in (None, "") else None,
        "buy_today": int(float(h.get("buy_today") or 0)),
        "sell_today": int(float(h.get("sell_today") or 0)),
    }


def _note_for(h: dict, date: str, label: str = "截图") -> str:
    s = (f"{date} {label}：{h['qty']} 股；券商摊薄成本 {h['cost']}；"
         f"市价 {h['price']:.3f}" if h.get("price") is not None else
         f"{date} {label}：{h['qty']} 股；券商摊薄成本 {h['cost']}")
    if h.get("pnl_amt") is not None:
        s += f"；参考盈亏 {h['pnl_amt']:+.2f}"
        if h.get("pnl_pct") is not None:
            s += f"（{h['pnl_pct']:+.3f}%）"
    if h.get("buy_today") or h.get("sell_today"):
        s += f"；当日买入 {h['buy_today']} / 卖出 {h['sell_today']}"
    if h.get("pre_close") is not None:
        s += f"；昨收 {h['pre_close']}"
    return s


def apply_snapshot(snap: dict, *, replace: bool = False, dry_run: bool = False) -> dict:
    date = str(snap.get("date") or datetime.now().strftime("%Y-%m-%d"))[:10]
    acc_key = str(snap.get("account") or "账户B")
    src_label = str(snap.get("source") or "截图")
    reason = f"{date} {src_label}对账"

    rows = [_holding_row(x) for x in (snap.get("holdings") or [])]
    if not rows:
        raise ValueError("snapshot.holdings 为空")
    codes = [r["code"] for r in rows]
    if len(set(codes)) != len(codes):
        raise ValueError("snapshot.holdings 有重复代码")
    by_code = {r["code"]: r for r in rows}

    man = hr.load_manual()
    auto = hr.load_auto()
    drop = []
    if replace:
        drop = sorted(c for c, e in man.items()
                      if isinstance(e, dict) and not str(c).startswith("_") and c not in by_code)
    elif any(c not in by_code for c in man):
        print("  提示：holdings_manual 中未出现在本次截图的代码（默认保留；清仓请传 --replace）：",
              [c for c in man if c not in by_code])

    patch = {}
    for r in rows:
        code = r["code"]
        before = dict(man.get(code) or {})
        if before and before.get("name") and r["name"] and before["name"] != r["name"]:
            print(f"  ! {code} 名称不一致：现有 {before['name']!r} vs 截图 {r['name']!r}（按截图）")
        e = dict(before)
        e.setdefault("name", r["name"] or code)
        if r["name"]:
            e["name"] = r["name"]
        if not e.get("gm_symbol"):
            e["gm_symbol"] = (("SHSE." if code.startswith(("6", "5")) else
                               "BJSE." if code.startswith(("4", "8", "92")) else "SZSE.") + code)
        e.setdefault("type", "etf" if code.startswith(("5", "1")) else "stock")
        # 成员关系派生：auto 侧已有该码 ⇒ pool 必须是 both（否则 checker 报漂移）
        e.setdefault("pool", "both" if code in auto else "manual")
        e.setdefault("base", 0)
        e["qty"] = r["qty"]
        e["cost"] = r["cost"]
        if r["pre_close"] is not None:
            e["pre_close"] = r["pre_close"]
        e["note"] = _note_for(r, date, src_label)
        patch[code] = e
        if not dry_run:
            print(f"  {code} qty {before.get('qty')} -> {r['qty']} | cost "
                  f"{before.get('cost')} -> {r['cost']} | pre {before.get('pre_close')} -> "
                  f"{e.get('pre_close')}")

    if not dry_run:
        hr.save_manual(patch, actor="reconcile", reason=reason)
        for code in drop:
            before = man.get(code)
            hr._audit_holdings_write(code, "reconcile-drop", reason, before, None, actor="reconcile")
        if drop:
            man2 = hr.load_manual()
            for code in drop:
                man2.pop(code, None)
            hr._atomic_write(hr.MANUAL_FILE, man2)
            print("  清仓移除：", drop)

    # ── holdings_daily_{date}.json ──
    dfp = os.path.join(STATE, f"holdings_daily_{date}.json")
    try:
        daily = json.load(open(dfp, encoding="utf-8"))
        if not isinstance(daily, dict):
            daily = {}
    except Exception:
        daily = {}
    daily.setdefault("date", date)
    daily.setdefault("source", "live")
    daily.setdefault("eod", True)
    hlist = [x for x in (daily.get("holdings") or []) if isinstance(x, dict)]
    hmap = {_norm_code(x.get("code")): x for x in hlist}
    # 已有行按截图覆盖（保留原顺序）；新码追加
    for c, h in hmap.items():
        if c in by_code:
            r = by_code[c]
            h.update({"name": h.get("name") or r["name"] or c, "qty": r["qty"],
                      "cost": r["cost"], "price": r["price"],
                      "pnl_amt": r["pnl_amt"], "pnl_pct": r["pnl_pct"]})
            if r["pre_close"] is not None:
                h["pre_close"] = r["pre_close"]
            if h.get("pre_close") and h.get("price"):
                h["change_pct"] = round((h["price"] / h["pre_close"] - 1) * 100, 2)
        elif c in drop:
            h.update({"qty": 0, "cost": None, "pnl_amt": None, "pnl_pct": None})
    for r in rows:
        if r["code"] not in hmap:
            hlist.append({
                "code": r["code"], "name": r["name"] or r["code"],
                "account": acc_key if acc_key in ("账户B", "账户C") else "东方",
                "type": "etf" if r["code"].startswith(("5", "1")) else "stock",
                "qty": r["qty"], "base": int((patch[r["code"]].get("base") or 0)),
                "cost": r["cost"], "pre_close": r["pre_close"], "price": r["price"],
                "change_pct": (round((r["price"] / r["pre_close"] - 1) * 100, 2)
                               if (r["price"] and r["pre_close"]) else None),
                "pnl_pct": r["pnl_pct"], "pnl_amt": r["pnl_amt"], "offline": False,
            })
    daily["holdings"] = hlist
    held = [x for x in hlist if (x.get("qty") or 0) > 0]
    tot_val = round(sum(float(x.get("qty") or 0) * float(x.get("price") or 0) for x in held), 2)
    tot_pnl = round(sum(float(x.get("pnl_amt") or 0) for x in held), 2)
    tot_cost = round(tot_val - tot_pnl, 2)
    summary = daily.setdefault("summary", {})
    summary.update({
        "total_value": tot_val, "total_cost": tot_cost, "total_pnl": tot_pnl,
        "total_pnl_pct": round(tot_pnl / tot_cost * 100, 2) if tot_cost else None,
    })
    asum = snap.get("account_summary") or {}
    if asum.get("available") is not None:
        summary["cash"] = summary["available"] = float(asum["available"])
        summary["cash_source"] = "accounts_config"
    daily["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if not dry_run:
        _atomic_json(dfp, daily)

    # ── accounts_config.json ──
    try:
        acc = json.load(open(ACC, encoding="utf-8"))
    except Exception:
        acc = {}
    accounts = acc.setdefault("accounts", {})
    entry = accounts.get(acc_key)
    if not isinstance(entry, dict):
        raise ValueError(f"accounts_config 里找不到账户 {acc_key!r}")
    entry["holdings"] = sorted(r["code"] for r in rows if r["qty"] > 0)
    if asum.get("total_capital") is not None:
        entry["total_capital"] = float(asum["total_capital"])
    if asum.get("available") is not None:
        entry["available"] = float(asum["available"])
    if asum.get("holdings_value") is not None:
        entry["holdings_value"] = float(asum["holdings_value"])
    else:
        entry["holdings_value"] = tot_val
    entry["updated"] = f"{date} {src_label}对账（成本价/持仓同步）"
    acc["_updated"] = (f"{time.strftime('%Y-%m-%d %H:%M')} {acc_key} 按 {date} {src_label}对账"
                       f"（总资产 {entry.get('total_capital')} / 可用 {entry.get('available')} / "
                       f"市值 {entry.get('holdings_value')}）")
    if not dry_run:
        _atomic_json(ACC, acc)

    out = {"ok": True, "dry_run": bool(dry_run), "date": date, "account": acc_key,
           "codes": codes, "dropped": drop,
           "summary": {"total_value": tot_val, "total_cost": tot_cost,
                       "total_pnl": tot_pnl, "total_pnl_pct": summary.get("total_pnl_pct"),
                       "available": summary.get("available")}}
    if dry_run:
        print("  [dry-run] 未写入任何文件")
    print(f"  完成：{date} {len(rows)} 只持仓 · 市值 {tot_val:,.2f} · 持仓盈亏 {tot_pnl:+,.2f}"
          f" · 总资产 {entry.get('total_capital')} · 可用 {entry.get('available')}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True, help="持仓截图解析出的 snapshot JSON 路径")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--replace", action="store_true",
                    help="截图里没有的手动持仓视为清仓并移除（默认保留）")
    a = ap.parse_args()
    with open(a.snapshot, encoding="utf-8") as f:
        snap = json.load(f)
    try:
        apply_snapshot(snap, replace=a.replace, dry_run=a.dry_run)
    except Exception as e:
        print(f"❌ {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
