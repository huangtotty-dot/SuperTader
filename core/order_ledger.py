# -*- coding: utf-8 -*-
"""券商委托/成交账本辅助（2026-12-30 任务书 B3，双策略共用）。

核心口径：
  · 计划价/委托限价（planned/order_limit）与实际成交（actual_*）严格分开；
  · 只有真实成交回报（status=2 部成 / status=3 已成交）才写实际字段；
    委托成功但未成交保持 actual_fill_qty=0、actual_fee="NA"、fill_status=submitted；
  · 券商未提供费用分项时 actual_fee/actual_total_cost 写 "NA"（unknown），
    绝不用模型费率或现金桥接值伪造官方费用；
  · 成交回报可能是累计值（filled_volume/filled_vwap/commission 等），重复/乱序/多笔
    回报按累计最大值幂等合并，绝不重复累加；
  · 卖出也记录在 ledger["orders"]，可逐笔与 order_status 事件、pending execution 勾稽。
"""
from __future__ import annotations

from typing import Any


FILLED_STATUS = 3
PARTIAL_STATUS = 2
CANCELED_STATUSES = {4, 5, 6, 7, 12}
REJECTED_STATUSES = {8, 9, 11}
TERMINAL_STATUSES = {3} | CANCELED_STATUSES | REJECTED_STATUSES
FEE_NA = "NA"


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def _intish(v):
    if v is None:
        return None
    f = float(v)
    return int(round(f)) if abs(f - round(f)) < 1e-9 else round(f, 4)


def _field(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def extract_order_id(obj: Any) -> str:
    """从 order 回调对象或 order_volume raw 返回值提取委托号（找不到返回 ""）。"""
    if obj is None:
        return ""
    rows = obj if isinstance(obj, (list, tuple)) else [obj]
    for row in rows:
        for k in ("id", "order_id", "orderId", "cl_ord_id", "clord_id", "cloid",
                  "entrust_no", "order_sys_id"):
            v = _field(row, k)
            if v not in (None, ""):
                return str(v)
    if isinstance(obj, (list, tuple)) and len(obj) == 1 and isinstance(obj[0], (list, tuple)):
        return extract_order_id(obj[0])
    return ""


def _first_num(order, keys, *, positive=False, nonnegative=False):
    for k in keys:
        v = _num(_field(order, k))
        if v is None:
            continue
        if positive and v <= 0:
            continue
        if nonnegative and v < 0:
            continue
        return v, k
    return None, ""


def _fee_value(order):
    for k in ("commission", "fee", "total_fee", "fees", "charge"):
        raw = _field(order, k)
        if raw is None:
            continue
        if isinstance(raw, dict):
            nums = [_num(v) for v in raw.values()]
            nums = [x for x in nums if x is not None]
            if nums:
                return round(sum(nums), 4), k
            continue
        v = _num(raw)
        if v is not None and v >= 0:
            return v, k
    return None, ""


def extract_order_fill(order: Any) -> dict:
    """解析 GM order 回调中与成交/费用相关的字段（缺字段为 None，不猜）。"""
    status = _field(order, "status")
    status_i = int(status) if _num(status) is not None else None
    order_qty = _num(_field(order, "volume"))
    if order_qty is None:
        order_qty = _num(_field(order, "order_volume"))

    filled = None
    for k in ("filled_volume", "filled_qty", "exec_volume", "deal_volume", "cum_volume"):
        v = _num(_field(order, k))
        if v is not None and v >= 0:
            filled = v
            break
    if filled is None and status_i == FILLED_STATUS and order_qty is not None:
        # 全部成交状态且无 filled_volume：以委托量作为已成交量（券商状态本身）
        filled = order_qty

    price = None
    for k in ("filled_vwap", "filled_price", "avg_price", "vwap"):
        v = _num(_field(order, k))
        if v is not None and v > 0:
            price = v
            break
    if price is None and status_i in (PARTIAL_STATUS, FILLED_STATUS):
        v = _num(_field(order, "price"))
        if v is not None and v > 0:
            price = v

    gross = None
    for k in ("filled_turnover", "filled_amount", "filled_amt", "turnover", "amount"):
        v = _num(_field(order, k))
        if v is not None and v >= 0:
            gross = v
            break
    fee, fee_key = _fee_value(order)
    return {
        "order_id": extract_order_id(order),
        "status": status_i,
        "order_qty": order_qty,
        "filled_qty": filled,
        "fill_price": price,
        "gross_amount": gross,
        "fee": fee,
        "fee_key": fee_key,
    }


def new_order_record(*, order_id: str = "", code: str = "", side: str = "BUY",
                     date: str = "", strategy: str = "", slot=None, reason: str = "",
                     order_limit_price=None, planned_qty=None, planned_amount=None,
                     planned_fee=None, planned_total_cost=None, submitted_at: str = "") -> dict:
    """委托成功后立即写入的计划记录（actual_* 全部为空/NA，不冒充成交）。"""
    return {
        "order_id": str(order_id or ""),
        "code": str(code or "").zfill(6) if str(code or "").isdigit() else str(code or ""),
        "side": str(side or "BUY").upper(),
        "date": str(date or "")[:10],
        "strategy": str(strategy or ""),
        "slot": slot,
        "reason": str(reason or ""),
        "submitted_at": str(submitted_at or ""),
        "fill_status": "submitted",
        "last_order_status": None,
        "order_limit_price": _intish(order_limit_price) if _num(order_limit_price) is not None
        else order_limit_price,
        "planned_qty": _intish(planned_qty),
        "planned_amount": round(float(planned_amount), 2) if _num(planned_amount) is not None else None,
        "planned_fee": round(float(planned_fee), 2) if _num(planned_fee) is not None else None,
        "planned_total_cost": (round(float(planned_total_cost), 2)
                               if _num(planned_total_cost) is not None else None),
        "price_basis": "order_limit_plan",
        "actual_fill_qty": 0,
        "actual_fill_price": None,
        "actual_fill_vwap": None,
        "actual_gross_amount": None,
        "actual_amount": None,
        "actual_fee": FEE_NA,
        "fee_basis": "broker_not_provided",
        "actual_total_cost": FEE_NA,
        "order_status_history": [],
    }


def find_order_record(ledger: dict, *, order_id: str = "", code: str = "",
                      side: str = "", strategy: str = "") -> dict | None:
    if not isinstance(ledger, dict):
        return None
    orders = ledger.get("orders") or []
    if order_id:
        for rec in reversed(orders):
            if isinstance(rec, dict) and str(rec.get("order_id") or "") == str(order_id):
                return rec
        for rec in reversed(ledger.get("entries") or []):
            if isinstance(rec, dict) and str(rec.get("order_id") or "") == str(order_id):
                return rec
    side_u = str(side or "").upper()
    code_s = str(code or "").zfill(6)
    for rec in reversed(orders):
        if not isinstance(rec, dict):
            continue
        if code_s and str(rec.get("code") or "").zfill(6) != code_s:
            continue
        if side_u and str(rec.get("side") or "").upper() != side_u:
            continue
        if strategy and str(rec.get("strategy") or "") != strategy:
            continue
        if rec.get("fill_status") in ("submitted", "partial"):
            return rec
    return None


def _append_history(rec: dict, sig: tuple) -> None:
    hist = rec.setdefault("order_status_history", [])
    if not isinstance(hist, list):
        hist = rec["order_status_history"] = []
    if not hist or tuple(hist[-1]) != sig:
        hist.append(list(sig))
        if len(hist) > 50:
            del hist[:-50]


def merge_order_status(rec: dict, fill: dict, *, now_str: str = "") -> dict:
    """把一次 order_status 回调幂等合并进 order/entry 记录（累计量取最大，重复不累加）。

    2026-12-30 F1：任何实际字段更新前先判断累计量是否倒退（inc_qty < old_qty）；
    倒退的旧回报只能追加 history，不得改 actual_*、fill_status 或 last_order_status。
    """
    if not isinstance(rec, dict) or not isinstance(fill, dict):
        return rec
    status = fill.get("status")
    old_qty = _num(rec.get("actual_fill_qty")) or 0.0
    inc_qty = _num(fill.get("filled_qty"))
    if inc_qty is None:
        inc_qty = 0.0
    is_fill_status = status in (PARTIAL_STATUS, FILLED_STATUS)
    old_terminal = rec.get("fill_status") in ("filled", "canceled", "rejected",
                                              "partially_canceled", "partial_rejected")
    # 先判定旧回报：早于本次实际成交的更低累计量，彻底忽略其字段覆盖
    older = bool(old_qty > 0 and inc_qty > 0 and inc_qty < old_qty - 1e-9
                 and (is_fill_status or status in TERMINAL_STATUSES))
    sig = (status, _intish(inc_qty), _intish(fill.get("fill_price")),
           _intish(fill.get("fee")), now_str)
    # 全成是不可被撤单/拒单覆盖的业务终态；此类冲突回调只留原始历史。
    # 不依赖回调到达先后或时间字段，避免零量旧撤单改写当前状态来源。
    if rec.get("fill_status") == "filled" and status in (CANCELED_STATUSES | REJECTED_STATUSES):
        _append_history(rec, sig)
        rec["terminal_order_status_ignored"] = True
        return rec
    if older:
        _append_history(rec, sig)
        rec["stale_order_status_ignored"] = True
        return rec

    same_qty = bool(old_qty > 0 and abs(float(inc_qty) - old_qty) <= 1e-9)
    if is_fill_status or (status in TERMINAL_STATUSES and inc_qty > 0):
        new_qty = max(old_qty, float(inc_qty))
    else:
        new_qty = old_qty

    if new_qty > 0:
        rec["actual_fill_qty"] = _intish(new_qty)
        price = _num(fill.get("fill_price"))
        if price is not None and price > 0:
            if newer := (new_qty > old_qty + 1e-9):
                rec["actual_fill_price"] = round(price, 6)
                rec["actual_fill_vwap"] = round(price, 6)
            elif rec.get("actual_fill_price") is None:
                rec["actual_fill_price"] = round(price, 6)
                rec["actual_fill_vwap"] = round(price, 6)
        gross = _num(fill.get("gross_amount"))
        px_now = _num(rec.get("actual_fill_price"))
        newer = new_qty > old_qty + 1e-9
        if gross is not None and gross >= 0:
            if newer or rec.get("actual_gross_amount") is None:
                rec["actual_gross_amount"] = round(gross, 2)
        elif rec.get("actual_gross_amount") is None and px_now is not None:
            rec["actual_gross_amount"] = round(new_qty * px_now, 2)
        elif newer and px_now is not None:
            rec["actual_gross_amount"] = round(new_qty * px_now, 2)
        rec["actual_amount"] = rec.get("actual_gross_amount")
        fee = _num(fill.get("fee"))
        if newer:
            if fee is not None and fee >= 0:
                rec["actual_fee"] = round(fee, 2)
                rec["fee_basis"] = "broker_reported"
                rec["fee_source_field"] = fill.get("fee_key") or ""
            else:
                # 新累计快照未给费用：旧累计费用不能冒充当前费用，更不能拼接当前总成本。
                rec["actual_fee"] = FEE_NA
                rec["fee_basis"] = "broker_not_provided"
                rec["fee_source_field"] = ""
        elif fee is not None and fee >= 0 and same_qty and rec.get("actual_fee") in (FEE_NA, None):
            # 相同累计量重复回报：仅允许补齐原缺失/NA 的合法券商费用，不覆盖已有值
            rec["actual_fee"] = round(fee, 2)
            rec["fee_basis"] = "broker_reported"
            rec["fee_source_field"] = fill.get("fee_key") or ""
        fee_now = _num(rec.get("actual_fee"))
        gross_now = _num(rec.get("actual_gross_amount"))
        if fee_now is not None and gross_now is not None:
            side = str(rec.get("side") or "BUY").upper()
            rec["actual_total_cost"] = round(gross_now + fee_now if side == "BUY"
                                             else gross_now - fee_now, 2)
        else:
            rec["actual_total_cost"] = FEE_NA

    order_qty = _num(rec.get("planned_qty"))
    if status == FILLED_STATUS:
        # 低于已有累计量的 status=3 已在 older 分支提前返回；非旧回报按券商全成状态处理
        derived = "filled"
    elif order_qty is not None and new_qty >= order_qty - 1e-9 and order_qty > 0 and new_qty > 0:
        derived = "filled"
    elif status == PARTIAL_STATUS:
        derived = "partial" if new_qty > 0 else "submitted"
    elif status in CANCELED_STATUSES:
        derived = "partially_canceled" if new_qty > 0 else "canceled"
    elif status in REJECTED_STATUSES:
        derived = "rejected" if new_qty <= 0 else "partial_rejected"
    else:
        derived = rec.get("fill_status") or "submitted"
    regressed = bool(old_terminal and status not in TERMINAL_STATUSES)
    if regressed:
        derived = rec.get("fill_status")
    rec["fill_status"] = derived
    if not regressed:
        rec["last_order_status"] = status
        rec["last_order_status_at"] = now_str
    _append_history(rec, sig)
    return rec


def record_order_submitted(ledger: dict, **kwargs) -> dict:
    """委托成功后登记到 ledger['orders']；返回记录。"""
    if not isinstance(ledger, dict):
        return {}
    rec = new_order_record(**kwargs)
    ledger.setdefault("orders", []).append(rec)
    return rec


def planned_fields(*, order_id: str = "", order_limit_price=None, planned_qty=None,
                   planned_amount=None, planned_fee=None, planned_total_cost=None,
                   submitted_at: str = "") -> dict:
    """给既有 buys entry 合并计划/实际空字段（保留历史 entry 自有字段）。"""
    rec = new_order_record(order_id=order_id, order_limit_price=order_limit_price,
                           planned_qty=planned_qty, planned_amount=planned_amount,
                           planned_fee=planned_fee, planned_total_cost=planned_total_cost,
                           submitted_at=submitted_at)
    return {k: v for k, v in rec.items()
            if k not in ("code", "side", "date", "strategy", "slot", "reason")}


def apply_order_status(ledger: dict, order: Any, *, code: str = "", side: str = "",
                       now_str: str = "") -> dict | None:
    """处理券商 order_status：匹配并更新 orders/entries 中的实际成交字段。"""
    if not isinstance(ledger, dict):
        return None
    fill = extract_order_fill(order)
    oid = fill.get("order_id") or ""
    side_u = str(side or "").upper() or None
    rec = find_order_record(ledger, order_id=oid, code=code, side=side_u or "")
    if rec is None:
        # 未匹配到委托登记（如外部/历史订单）：也建立一条独立回报记录，不丢失实际成交
        rec = new_order_record(order_id=oid, code=code, side=side_u or "BUY",
                               date=now_str[:10] if now_str else "",
                               strategy="", reason="unmatched_order_status")
        ledger.setdefault("orders", []).append(rec)
    if oid and not rec.get("order_id"):
        rec["order_id"] = oid
    merge_order_status(rec, fill, now_str=now_str)
    # 买入槽位 entry 与 order 记录同 order_id 时同步实际字段，便于 UI/持仓勾稽
    for ent in ledger.get("entries") or []:
        if not isinstance(ent, dict):
            continue
        same_id = bool(oid and str(ent.get("order_id") or "") == str(oid))
        same_code = ((not oid or not ent.get("order_id"))
                     and str(ent.get("code") or "").zfill(6) == str(code or "").zfill(6)
                     and str(ent.get("date") or "")[:10] == str(rec.get("date") or "")[:10])
        if same_id or (same_code and str(ent.get("side") or "BUY").upper() == "BUY"):
            if oid and not ent.get("order_id"):
                ent["order_id"] = oid
            merge_order_status(ent, fill, now_str=now_str)
    return rec


__all__ = [
    "FILLED_STATUS", "PARTIAL_STATUS", "CANCELED_STATUSES", "REJECTED_STATUSES",
    "FEE_NA", "extract_order_id", "extract_order_fill", "new_order_record",
    "find_order_record", "merge_order_status", "record_order_submitted",
    "planned_fields", "apply_order_status",
]
