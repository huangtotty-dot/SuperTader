# -*- coding: utf-8 -*-
"""fillbackfill.py — 超跌跳空确认 · **fill 事件驱动回填**（2026-10-19 任务B）。

## 根因（2026-10-19 复盘实证）

GM 仿真终端**同步下单回报**里 `order_id` 恒空、`filled_qty` 恒 0，真实成交是**异步事件**
（宿主 `gm_main.on_order_status` 收到 status==3 后写 `t_io/bridge/events_*.jsonl`）。
于是两条失真链：

  · **卖侧**：executor 下单后账本不剔除；10-16 加的迟确认兜底（按账户持仓变化轮询，
    窗口≈6s）在 10-19 601118（成交于窗口关闭后 1.4s）再度漏单 ⇒ 连续两天手工 RECONCILE。
  · **买侧**：`register_buys_to_book`「挂单即入账」按计划数+委托价入账，成交回报**从不**
    回写 ⇒ fills_2026-10-16/10-19 所有买单 filled_qty=0、order_id=""，
    601118 账本 entry_price=6.53（委托价）vs 真实成交 6.59。

## 方案

宿主成交回调（`gm_main.on_order_status` status==3，已过孤儿闸/防重闸）即调
`apply_fill(book_dir, event)`：

  · **卖出**：账本剔除/减量；全平则条目移入 `closed` 并补 `exit_date/exit_price/
    exit_qty/exit_reason/exit_fee`（沿用 10-16/10-19 手工 RECONCILE 的字段口径）；
    同时修正当日 `sells_morning_/sells_close_{date}.json` 里匹配的 submitted 留痕。
  · **买入**：以真实 `filled_qty/filled_price` **修正**入账（把 register 记下的
    「qty_placed@委托价」份额原地换成「成交qty@真实价」，数量与加权价都重算）；
    同时修正 `fills_{date}.json` 匹配买单留痕（status→filled_by_event 等）。

executor 的迟确认兜底**保留不删**（双保险）；两者叠加安全——见下「并发与幂等」。

## 2026-10-21 委托终态回填（apply_reject）

根因：宿主原拒单分支（`gm_main.on_order_status` status∈4/5/6/8/12）只写 write_reject/
write_risk，从不回填 OSC——而买侧「挂单即入账」，委托未成交即终态 ⇒ 账本虚挂 +
fills 留痕永远 submitted + summary `rejected_count=0` 虚报（10-21 002591/688028 实证）。
`apply_reject(book_dir, event)` 对称于 `apply_fill`：按原始状态把留痕分别修为
rejected/cancelled/expired、BUY 时把该笔未成交虚挂份额从账本剔除（加权反算还原旧成本）。
SELL 终态若携带累计 filled_qty/filled_vwap/fee，先按累计量与留痕已有量之差补真实成交，
再写终态并清剩余量；累计 VWAP/费用覆盖留痕，重复终态不重复扣账或叠加费用。
status=6 是待撤在途而非终态，直接跳过且不释放任何份额。

## 并发与幂等

  · GM SDK 单一事件派发线程（2026-09-11 事故注释实证：on_bar 阻塞会让 fill 排队）⇒
    本回调**绝不**与 executor 钩子并发执行；回调跑时钩子已 `save_book` 完毕。
    即便如此，本模块每次 apply 都**重新从磁盘读账本**、写完 **tmp+os.replace 原子落盘**。
  · 幂等三层：① 应用日志 `fill_backfill_journal.jsonl` 事件唯一键去重；
    ② 语义守卫——卖出目标条目已不存在 / 买入匹配留痕已 filled ⇒ 直接跳过；
    ③ 迟确认先成交回填的场景下，本回调看到账本已剔除 ⇒ no-op（不会二次减量）。
  · 唯一键 = `日期|code|side|qty|成交价(4位)|回报时间`。同一事件重放（回调+轮询补记）
    键相同 ⇒ 跳过；两笔**参数全同**的真实独立成交靠 ② 的语义守卫兜底。

⚠️ 本模块**不 import gm.api**（仓规）；不读账户、不下单——纯账本/留痕修正。
⚠️ 仅 MODE_LIVE 接线（宿主侧闸）；回测/干跑不经过这里。
⚠️ 已知边界：A 股仿真市价单实为「全成或全拒」，买单多段部分成交时，首笔按
   「委托量→真实成交量」换量换价，后续分笔只修价不修量；数量残差由卖前
   `reconcile_book` 按账户夹紧兜底（与既有纪律一致）。
"""
from __future__ import annotations

import json
import math
import os
from datetime import datetime

from . import executor
try:
    from core.diag_metrics import swallow as _swallow
except ImportError:  # 路径未就绪的极端环境：计数降级为空操作，绝不崩主链（P1-6）
    def _swallow(*_a, **_k):
        return None

JOURNAL_FILE = "fill_backfill_journal.jsonl"

# 与 executor._TERMINAL_BAD 同义（不 import 私有名，避免耦合内部常量演化）
_BAD_STATUS = {"rejected", "expired", "cancelled"}


# ════════════════════════ 工具 ════════════════════════

def fill_key(event: dict) -> str:
    """事件唯一键（幂等锚）。"""
    ts = str(event.get("time") or "")
    try:
        px = "%.4f" % float(event.get("price") or 0)
    except (TypeError, ValueError):
        px = "0"
    return "%s|%s|%s|%s|%s|%s" % (
        ts[:10], str(event.get("code") or ""), str(event.get("side") or "").upper(),
        int(event.get("qty") or 0), px, ts)


def _atomic_dump(payload: dict, fp: str) -> None:
    """原子落盘（tmp + os.replace）——账本/留痕**必须**走这里（GUI/复盘可能正在读）。"""
    os.makedirs(os.path.dirname(fp), exist_ok=True)
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False, indent=2))
    os.replace(tmp, fp)


def _load_json(fp: str):
    """读取 UTF-8 JSON；缺失、损坏或读取失败时返回 None。"""
    try:
        with open(fp, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        _swallow("exec.oversold_gap_confirm.fillbackfill._load_json")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None


def _journal_keys(book_dir: str) -> set:
    """读应用日志的全部事件键（一年几百条量级，全量读无压力）。"""
    keys = set()
    fp = os.path.join(book_dir, JOURNAL_FILE)
    if not os.path.exists(fp):
        return keys
    try:
        with open(fp, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    k = (json.loads(line) or {}).get("key")
                    if k:
                        keys.add(k)
                except Exception:
                    _swallow("exec.oversold_gap_confirm.fillbackfill._journal_keys")  # 原静默吞点：计数化（P1-6 三批），行为等价
                    continue
    except Exception:
        _swallow("exec.oversold_gap_confirm.fillbackfill._journal_keys")  # 原静默吞点：计数化（P1-6 三批），行为等价
    return keys


def _journal_append(book_dir: str, rec: dict) -> None:
    """追加一条应用日志（失败静默——语义守卫是第二道保险）。"""
    try:
        fp = os.path.join(book_dir, JOURNAL_FILE)
        os.makedirs(book_dir, exist_ok=True)
        with open(fp, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        _swallow("exec.oversold_gap_confirm.fillbackfill._journal_append")  # 原静默吞点：计数化（P1-6 三批），行为等价


def reconcile_day_state(book_dir: str, date: str, fills=None):
    """以最新 fills 重建 day_state.pending，并同步真实 ID、已成交量和剩余量。

    只有磁盘上的 fills 才是本函数的真源；day_state 不存在时只返回对账结果，不凭空
    创建首轮状态。补单钩子在每轮前也调用它，因此 `no_open_order` 本身从不清 pending。
    """
    from . import backfill
    fresh = fills if isinstance(fills, dict) else _load_json(
        os.path.join(book_dir, "fills_%s.json" % date))
    if not isinstance(fresh, dict):
        return None
    pending = backfill.pending_from_fills(fresh)
    fp = os.path.join(book_dir, "day_state_%s.json" % date)
    state = _load_json(fp)
    if isinstance(state, dict):
        state["pending"] = pending
        _atomic_dump(state, fp)
    return {"fills": fresh, "pending": pending, "day_state": state}


def sync_morning_cash_state(book_dir: str, date: str):
    """从卖单留痕重算已确认净回款，并幂等更新 day_state 的现金恢复目标。

    目标仅在“卖前真实基线可读且确有带真实成交价的成交”时生成。部分成交只计已成交
    数量；重复事件通过累计量重算而非增量累加。未成交、撤拒及无价确认均不编造目标。
    """
    fp = os.path.join(book_dir, "day_state_%s.json" % date)
    state = _load_json(fp)
    if not isinstance(state, dict):
        return None
    cash = state.get("morning_cash")
    if not isinstance(cash, dict) or str(cash.get("date")) != str(date):
        return None
    fills = _load_json(os.path.join(book_dir, "sells_morning_%s.json" % date)) or {}
    proceeds = 0.0
    awaiting, terminals, unpriced = [], [], []
    for rec in fills.get("sells") or []:
        placed = max(0, int(rec.get("qty_placed") or 0))
        filled = min(placed, max(0, int(rec.get("filled_qty") or 0)))
        status = str(rec.get("status") or "")
        code = str(rec.get("code") or "")
        try:
            price = float(rec.get("filled_price") or 0)
        except (TypeError, ValueError):
            price = 0.0
        if filled > 0 and price > 0:
            fee = rec.get("fee_actual")
            if fee is None:
                fee = rec.get("fee_est")
            try:
                proceeds += filled * price - float(fee or 0)
            except (TypeError, ValueError):
                # 费用异常时不放弃真实成交量；用零费用只会形成更高等待目标，预算仍受真实现金约束。
                proceeds += filled * price
        elif filled > 0:
            unpriced.append(code)
        if placed > 0 and status not in _BAD_STATUS and status != "error" and (
                filled < placed or (filled > 0 and price <= 0)
                or status in ("submitted", "partial")):
            awaiting.append(code)
        if status in _BAD_STATUS or status == "error":
            terminals.append(code)
    proceeds = max(0.0, proceeds) if math.isfinite(proceeds) else 0.0
    target = None
    baseline = cash.get("baseline_available")
    try:
        baseline = float(baseline)
        if math.isfinite(baseline) and baseline >= 0 and proceeds > 0:
            candidate = baseline + proceeds
            if math.isfinite(candidate):
                target = candidate
    except (TypeError, ValueError, OverflowError):
        target = None
    cash.update(confirmed_net_proceeds=proceeds, target_available=target,
                awaiting_codes=sorted(set(awaiting)),
                terminal_codes=sorted(set(terminals)),
                unpriced_fill_codes=sorted(set(unpriced)),
                synced_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    state["morning_cash"] = cash
    _atomic_dump(state, fp)
    return dict(cash)


# ════════════════════════ 留痕修正（fills_/sells_ json） ════════════════════════

def _find_unconfirmed_buy_rec(fills: dict, code: str, order_id=None,
                              include_priceless_race=False):
    """找对应未全成买单；真实 ID 优先精确匹配，旧空 ID 记录可被真实回报认领。

    无价撤单竞态已写成 filled_by_event 且数量可能已全成；带价真实 fill 到达时，
    include_priceless_race=True 允许重新找到该记录补价，而不是误判重复后兜底加仓。
    同步路径的 status=filled 无价记录不在此列，仍按既有幂等守卫跳过。
    """
    candidates = []
    for rec in reversed(fills.get("buys") or []):
        if str(rec.get("code")) != str(code):
            continue
        if int(rec.get("qty_placed") or 0) <= 0:
            continue
        if rec.get("status") in _BAD_STATUS:
            continue
        is_full = int(rec.get("filled_qty") or 0) >= int(rec.get("qty_placed") or 0)
        priceless_race = (include_priceless_race and is_full
                          and rec.get("status") == "filled_by_event"
                          and not rec.get("filled_price"))
        if is_full and not priceless_race:
            continue
        candidates.append(rec)
    if order_id:
        wanted = str(order_id)
        for rec in candidates:
            if str(rec.get("order_id") or rec.get("id") or "") == wanted:
                return rec
        # 真实 ID 只能认领唯一空 ID 留痕；多个空候选绝不按时间/代码猜测。
        blank = [rec for rec in candidates
                 if not str(rec.get("order_id") or rec.get("id") or "")]
        return blank[0] if len(blank) == 1 else None
    # 空 ID 事件也只有唯一活动候选才可认领。
    return candidates[0] if len(candidates) == 1 else None


def _already_confirmed_buy_rec(fills: dict, code: str, qty: int, price: float) -> bool:
    """语义守卫②：存在同 code 且已确认数量 ≥ 本次事件的买单留痕 ⇒ executor 同步路径
    （或先前事件）已入账，跳过。

    价格条件放宽：同步成交（轮询 filled）时 `filled_price` 可能为 None
    （register 会回退用委托价入账，数量/价都已正确）⇒ 此时只按数量判定。
    """
    for rec in reversed(fills.get("buys") or []):
        if str(rec.get("code")) != str(code):
            continue
        _fq = int(rec.get("filled_qty") or 0)
        if _fq <= 0 or _fq < int(qty):
            continue
        _fp = rec.get("filled_price")
        if not _fp:                              # 同步成交无价 ⇒ 数量匹配即视为已入账
            return True
        try:
            if abs(float(_fp) - float(price)) < 1e-6:
                return True
        except (TypeError, ValueError):
            _swallow("exec.oversold_gap_confirm.fillbackfill._already_confirmed_buy_rec")  # 原静默吞点：计数化（P1-6 三批），行为等价
            continue
    return False


def _sync_existing_intent(book_dir, date, rec, log):
    """只更新 SDK 前已存在的意图；旧留痕无意图时不事后补造证明。"""
    if not isinstance(rec, dict) or not rec.get("intent_id"):
        return
    try:
        executor.sync_order_intent_from_record(book_dir, date, rec)
    except Exception as exc:
        rec["intent_sync_error"] = str(exc)
        log("[FB] ⚠️ order_intent 同步失败 %s %s: %s" % (
            rec.get("code"), rec.get("order_id"), exc))


def _fix_buy_fills_file(book_dir: str, date: str, code: str, qty: int,
                        price: float, fee, order_id: str, log) -> dict | None:
    """修正 fills_{date}.json 里匹配的买单留痕；返回被修正的 rec（未命中/失败 → None）。"""
    fp = os.path.join(book_dir, "fills_%s.json" % date)
    fills = _load_json(fp)
    if not isinstance(fills, dict):
        return None
    rec = _find_unconfirmed_buy_rec(
        fills, code, order_id,
        include_priceless_race=price is not None and float(price) > 0)
    if rec is None:
        return None
    rec["status"] = "filled_by_event"
    rec["filled_qty"] = max(int(rec.get("filled_qty") or 0), int(qty))
    raw_price = None
    if price is not None and float(price) > 0:
        raw_price = float(price)
        # 原始高精度 VWAP 同时用于留痕、成交额与越界判定，不做有损写回。
        rec["filled_price"] = raw_price
        rec["filled_notional"] = int(rec["filled_qty"]) * raw_price
    elif not rec.get("filled_price"):
        rec["filled_notional"] = None
    if fee:
        # 真实费用完整保留；两位小数仅用于展示，不能破坏生产锚点与跨重启恢复。
        rec["fee_actual"] = float(rec.get("fee_actual") or 0) + float(fee)
    if order_id:
        rec["order_id"] = str(order_id)
    executor._settle_buy_budget_record(rec)
    if rec.get("budget_bound_breach"):
        rec["budget_bound_breach"]["source"] = "async_fill"
    rec["fill_confirmed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        summary = dict(fills.get("summary") or {})
        summary.update(executor._buys_summary(fills.get("buys") or []))
        summary["fills_event_confirmed"] = int(summary.get("fills_event_confirmed") or 0) + 1
        fills["summary"] = summary
    except Exception:
        _swallow("exec.oversold_gap_confirm.fillbackfill._fix_buy_fills_file")  # 原静默吞点：计数化（P1-6 三批），行为等价
    try:
        _atomic_dump(fills, fp)
        _rep_fp = os.path.join(book_dir, "exec_report_%s.json" % date)
        _rep = _load_json(_rep_fp)
        if isinstance(_rep, dict):
            _rep["summary"] = fills.get("summary")
            _atomic_dump(_rep, _rep_fp)
    except Exception as e:
        log("[FB] ⚠️ fills 留痕修正落盘失败（账本已修）: %s" % e)
    _sync_existing_intent(book_dir, date, rec, log)
    return rec


def _find_sell_rec(book_dir: str, date: str, code: str, order_id=None):
    """真实 ID 精确匹配；真实/空 ID 都只在空留痕候选唯一时允许认领。"""
    wanted = str(order_id or "")
    blank_matches, empty_matches = [], []
    for tag in ("morning", "close"):
        fp = os.path.join(book_dir, "sells_%s_%s.json" % (tag, date))
        fills = _load_json(fp)
        if not isinstance(fills, dict):
            continue
        for rec in reversed(fills.get("sells") or []):
            if str(rec.get("code")) != str(code):
                continue
            if int(rec.get("qty_placed") or 0) <= 0:
                continue
            if rec.get("status") in _BAD_STATUS:
                continue
            existing = str(rec.get("order_id") or rec.get("id") or "")
            if wanted and existing == wanted:
                return fills, fp, rec
            empty_matches.append((fills, fp, rec))
            if wanted and not existing:
                blank_matches.append((fills, fp, rec))
    if wanted and len(blank_matches) == 1:
        return blank_matches[0]
    if not wanted and len(empty_matches) == 1:
        return empty_matches[0]
    return None, None, None


def _find_sell_rec_for_terminal(book_dir: str, date: str, code: str, order_id=None):
    """终态专用认领：活动/终态都参与归属校验，但绝不放宽普通 fill 的过滤器。

    返回 ``(fills, path, rec, error)``。真实 ID 无精确命中时只能认领唯一空 ID
    留痕；空 ID 事件只能在全部候选唯一时认领。所有不唯一/错配都 fail-closed。
    """
    wanted = str(order_id or "")
    candidates = []
    for tag in ("morning", "close"):
        fp = os.path.join(book_dir, "sells_%s_%s.json" % (tag, date))
        fills = _load_json(fp)
        if not isinstance(fills, dict):
            continue
        for rec in reversed(fills.get("sells") or []):
            if str(rec.get("code")) != str(code):
                continue
            if int(rec.get("qty_placed") or 0) <= 0:
                continue
            candidates.append((fills, fp, rec))
    if wanted:
        exact = [item for item in candidates
                 if str(item[2].get("order_id") or item[2].get("id") or "") == wanted]
        if len(exact) == 1:
            return (*exact[0], "")
        if len(exact) > 1:
            return None, None, None, "order_id_ambiguous"
        blank = [item for item in candidates
                 if not str(item[2].get("order_id") or item[2].get("id") or "")]
        if len(blank) == 1:
            return (*blank[0], "")
        if len(blank) > 1:
            return None, None, None, "blank_order_id_ambiguous"
        return None, None, None, "order_id_mismatch"
    if len(candidates) == 1:
        return (*candidates[0], "")
    if len(candidates) > 1:
        return None, None, None, "order_id_required_ambiguous"
    return None, None, None, "sell_order_not_found"


def _refresh_sell_summary(fills, open_after=None):
    """成交/终态共用完整卖侧摘要，保留持有到期与柜台 expired 的独立口径。"""
    rows = fills.get("sells") or []
    summary = dict(fills.get("summary") or {})
    horizon = sum(1 for r in rows
                  if r.get("reason") == "horizon_expired" and int(r.get("qty_placed") or 0) > 0)
    summary.update({
        "sells_planned": len(rows),
        "sells_placed": sum(1 for r in rows if int(r.get("qty_placed") or 0) > 0),
        "sells_filled": sum(1 for r in rows if int(r.get("filled_qty") or 0) > 0),
        **executor._sell_order_terminal_summary(rows),
        "stop_count": sum(1 for r in rows if r.get("reason") == "sl5_deep"
                          and int(r.get("qty_placed") or 0) > 0),
        "pop_count": sum(1 for r in rows if r.get("reason") == "pop_sell"
                         and int(r.get("qty_placed") or 0) > 0),
        "notional_placed": round(sum(
            (r.get("filled_qty") or r.get("qty_placed") or 0)
            * (r.get("filled_price") or r.get("price") or 0)
            for r in rows if int(r.get("qty_placed") or 0) > 0), 2),
        "expired_count": horizon,
        "horizon_expired_count": horizon,
    })
    if open_after is not None:
        summary["open_after"] = int(open_after)
    fills["summary"] = summary


def _fix_sell_fills_file(book_dir: str, date: str, code: str, qty: int,
                         price: float, fee, log, order_id="", matched=None,
                         preserve_terminal=False, enrich=False) -> str:
    """按累计成交修正卖单留痕；累计 VWAP/费用覆盖旧值，不做有损写回。

    终态重放传入已精确认领的 ``matched``，避免重新走排除终态的普通过滤器。
    ``preserve_terminal`` 只保护 cancelled/expired/rejected，不阻止活动单正常记成交。
    """
    fills, fp, hit = matched if matched is not None else _find_sell_rec(
        book_dir, date, code, order_id)
    if hit is None:
        return ""
    if not enrich and (int(hit.get("filled_qty") or 0) >= int(hit.get("qty_placed") or 0)
                       and float(hit.get("filled_price") or 0) > 0):
        return str(hit.get("reason") or "")
    # 全成数量先到、真实 VWAP 后到时仍须补价；_apply_sell 的 delta<=0 守卫
    # 保证这里只修留痕/现金目标，不会再次扣减持仓。终态同量重放也允许修正累计价费。
    reason = str(hit.get("reason") or "")
    old_terminal = str(hit.get("status") or "") in _BAD_STATUS
    before = (hit.get("filled_qty"), hit.get("filled_price"), hit.get("fee_actual"),
              str(hit.get("order_id") or ""))
    if not (preserve_terminal and old_terminal):
        hit["status"] = "filled_by_event"
    hit["filled_qty"] = max(int(hit.get("filled_qty") or 0), int(qty))
    hit["filled_price"] = float(price)
    if fee is not None:
        hit["fee_actual"] = float(fee)
    if order_id:
        hit["order_id"] = str(order_id)
    after = (hit.get("filled_qty"), hit.get("filled_price"), hit.get("fee_actual"),
             str(hit.get("order_id") or ""))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if preserve_terminal and old_terminal:
        if before != after:
            hit["fill_enriched_at"] = now
    else:
        hit["fill_confirmed_at"] = now
    try:
        _refresh_sell_summary(fills)
        _atomic_dump(fills, fp)
    except Exception as e:
        log("[FB] ⚠️ sells 留痕修正落盘失败（账本已修）: %s" % e)
    _sync_existing_intent(book_dir, date, hit, log)
    return reason


def _fix_sell_open_after(book_dir: str, date: str, code: str, open_after, log,
                         order_id="", matched=None) -> None:
    """补写本阶段已确认持仓数，绝不覆盖不可变的决策 ``open_after``。

    新调用方传入当前 ``open_pos`` 字典；保留旧整数参数仅作签名兼容，此时从磁盘重读
    当前账本。新产物的范围固定为「本轮 sells 代码 ∪ 决策时 book_open 快照」，后续无关
    新买不会混入；缺 book_open 的旧文件才兼容并入当前账本代码，并保留其旧决策基数。
    """
    fills, fp, hit = matched if matched is not None else _find_sell_rec(
        book_dir, date, code, order_id)
    if hit is None:
        return
    try:
        current_open = open_after if isinstance(open_after, dict) else dict(
            (executor.load_book(book_dir).get("open") or {}))
        scope = {str(r.get("code") or "") for r in (fills.get("sells") or [])
                 if r.get("code")}
        snapshot = fills.get("book_open")
        if isinstance(snapshot, dict):
            scope.update(str(c) for c in snapshot)
        else:
            # 旧文件没有决策持仓快照，无法无证据还原完整集合；仅作兼容，不回改历史文件。
            scope.update(str(c) for c in current_open)
        _refresh_sell_summary(fills)
        summary = fills["summary"]
        decision_after = summary.get("open_after_decision")
        if decision_after is None:
            decision_after = summary.get("open_after", len(snapshot or {}))
        summary.setdefault("open_after", decision_after)
        summary["open_after_decision"] = decision_after
        summary["open_before"] = int(summary.get("open_before", len(scope)))
        summary["open_after_scope"] = "stage_sells_union_book_open"
        summary["open_confirmed"] = sum(1 for c in scope if c in current_open)
        summary["open_confirmed_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        summary["open_confirmed_scope"] = "stage_sells_union_book_open"
        summary["book_open_current_total"] = len(current_open)
        _atomic_dump(fills, fp)
    except Exception as e:
        log("[FB] ⚠️ sells open_confirmed 落盘失败（账本已修）: %s" % e)


# ════════════════════════ 主入口 ════════════════════════

def apply_fill(book_dir: str, event: dict, log=print) -> dict | None:
    """把一条 fill 事件回填进持仓账本（+ 修正当日留痕）。幂等；全程 fail-open 由调用方兜底。

    event 字段（与 events_*.jsonl 的 fill 行同构，宿主回调构造）：
        time / code / side∈{BUY,SELL} / qty / price / order_id / fee / fill_vwap
    返回动作描述 dict（跳过返回 {"action": "skipped", ...}；事件非法返回 None）。
    """
    code = executor.code_of(event.get("code")) or str(event.get("code") or "")
    side = str(event.get("side") or "").upper()
    ts = str(event.get("time") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    date = ts[:10]
    try:
        qty = int(event.get("qty") or 0)
        price = float(event.get("fill_vwap") or event.get("price") or 0)
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.fillbackfill.apply_fill")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None
    if not code or side not in ("BUY", "SELL") or qty <= 0 or price <= 0 or len(date) != 10:
        return None
    fee = event.get("fee")
    order_id = str(event.get("order_id") or "")

    key = fill_key({**event, "code": code, "side": side, "qty": qty, "price": price,
                    "time": ts})

    book = executor.load_book(book_dir)
    open_pos = book.setdefault("open", {})

    # ── 幂等①：日志键去重 ──
    if key in _journal_keys(book_dir):
        return {"action": "skipped", "reason": "duplicate_key", "key": key,
                "code": code, "side": side}

    if side == "SELL":
        result = _apply_sell(book, open_pos, book_dir, date, code, qty, price,
                             fee, order_id, log)
    else:
        result = _apply_buy(book, open_pos, book_dir, date, code, qty, price,
                            fee, order_id, log)

    if result is None:                      # 语义守卫判定为重复/无对象 ⇒ 不动账本
        result = {"action": "skipped", "reason": "semantic_guard",
                  "code": code, "side": side, "qty": qty, "price": price}
    else:
        if side == "SELL":
            _fix_sell_open_after(book_dir, date, code, open_pos, log,
                                 order_id=order_id)
        _atomic_dump(book, os.path.join(book_dir, executor.BOOK_FILE))

    result["key"] = key
    # fills 已落盘后立刻同步当日 pending：后续补单轮只以最新留痕判定是否仍需撤单。
    reconcile_day_state(book_dir, date)
    if side == "SELL":
        try:
            sync_morning_cash_state(book_dir, date)
        except Exception as exc:
            log("[FB] ⚠️ 早盘现金目标同步失败（不虚构回款、不影响账本）: %s" % exc)
    _journal_append(book_dir, {**result, "event": {"time": ts, "code": code, "side": side,
                                                   "qty": qty, "price": price,
                                                   "order_id": order_id},
                                 "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    return result


def _apply_sell(book, open_pos, book_dir, date, code, qty, price, fee, order_id, log,
                matched=None, terminal=False):
    """卖出回填：精确认领后只应用累计成交差额，防止同票多单串账/终态重扣。"""
    _fills, _fp, rec = matched if matched is not None else _find_sell_rec(
        book_dir, date, code, order_id)
    if rec is None:
        # 有活动卖单但无法唯一认领时，绝不能绕过留痕直接删持仓。
        for tag in ("morning", "close"):
            payload = _load_json(os.path.join(book_dir, "sells_%s_%s.json" % (tag, date))) or {}
            if any(str(r.get("code")) == str(code)
                   and int(r.get("qty_placed") or 0) > 0
                   and r.get("status") not in _BAD_STATUS
                   for r in (payload.get("sells") or [])):
                log("[FB] SELL %s order_id=%s 无法唯一匹配活动卖单 ⇒ 账本不动"
                    % (code, order_id))
                return None
    prior = int(rec.get("filled_qty") or 0) if rec else 0
    placed = int(rec.get("qty_placed") or 0) if rec else 0
    reason = str(rec.get("reason") or "") if rec else ""
    if terminal and rec is not None and qty > placed:
        log("[FB] ⛔ SELL %s 终态累计量 %d > 委托量 %d ⇒ 闭锁" % (code, qty, placed))
        return {"action": "blocked", "reason": "cumulative_exceeds_placed",
                "code": code, "qty": qty, "qty_placed": placed}
    delta = int(qty) - prior
    if terminal and rec is not None and delta < 0:
        log("[FB] ⛔ SELL %s 终态累计量倒退 %d < 已记录 %d ⇒ 闭锁"
            % (code, qty, prior))
        return {"action": "blocked", "reason": "cumulative_quantity_regression",
                "code": code, "qty": qty, "recorded_qty": prior}
    if rec is not None and delta <= 0:
        # 数量已入账仍允许终态累计 VWAP/费用覆盖留痕，但账本绝不重复扣减。
        _fix_sell_fills_file(book_dir, date, code, qty, price, fee, log,
                             order_id=order_id, matched=matched,
                             preserve_terminal=terminal, enrich=terminal)
        log("[FB] SELL %s %d股@%.4f：executor 已扣账 %d 股（%s）⇒ 账本不动"
            % (code, qty, price, prior, rec.get("status")))
        return None
    entry = open_pos.get(code)
    if entry is None:
        # 迟确认兜底/先前事件已剔除 ⇒ 幂等跳过（不二次减量）
        log("[FB] SELL %s %d股@%.4f：账本已无该票（迟确认或先前事件已回填）⇒ 跳过"
            % (code, qty, price))
        return None
    _fix_sell_fills_file(book_dir, date, code, qty, price, fee, log,
                         order_id=order_id, matched=matched,
                         preserve_terminal=terminal, enrich=terminal)
    oq = int(entry.get("qty") or 0)
    nq = oq - delta
    if nq <= 0:
        open_pos.pop(code, None)
        closed = book.setdefault("closed", {})
        closed[code] = {**entry,
                        "exit_date": date, "exit_price": float(price),
                        "exit_qty": oq, "exit_reason": reason or "event_backfill",
                        "exit_fee": (float(fee) if fee is not None else None),
                        "closed_by": "fill_event"}
        log("[FB] SELL %s %d股@%.4f 全平 ⇒ 账本剔除，入 closed（%s）"
            % (code, oq, price, reason or "event_backfill"))
        return {"action": "sell_closed", "code": code, "qty": oq, "price": price,
                "exit_reason": reason or "event_backfill",
                "detail": "open %d→0，入 closed" % oq}
    entry["qty"] = nq
    entry.setdefault("partial_exits", []).append(
        {"date": date, "qty": delta, "price": float(price),
         # partial_exits 记录本次差额的对应费用不可由累计费可靠拆分；保留事件原值供审计，
         # 现金与卖单真源始终按最新累计 fee 重算，绝不在此处累加净回款。
         "fee": (float(fee) if fee is not None else None),
         "reason": reason or "event_backfill"})
    log("[FB] SELL %s %d股@%.4f 部分回填（executor 已扣 %d）⇒ 账本 %d→%d"
        % (code, qty, price, prior, oq, nq))
    return {"action": "sell_reduced", "code": code, "qty": delta, "price": price,
            "exit_reason": reason or "event_backfill",
            "detail": "open %d→%d（executor 已扣 %d）" % (oq, nq, prior)}



def _dev_fields_from_rec(rec):
    """成交回填从同一委托留痕继承入场 prev_close/ma20/dev20，缺失保持 None。"""
    rec = rec if isinstance(rec, dict) else {}
    prev_close = rec.get("prev_close")
    ma20 = rec.get("ma20")
    dev20 = rec.get("dev20")
    try:
        pc = float(prev_close) if prev_close is not None else None
    except (TypeError, ValueError):
        pc = None
    try:
        ma = float(ma20) if ma20 is not None else None
    except (TypeError, ValueError):
        ma = None
    if (dev20 is None or not isinstance(dev20, (int, float))) and pc and ma and pc > 0 and ma > 0:
        dev20 = round(pc / ma - 1.0, 6)
    try:
        dev_val = round(float(dev20), 6) if dev20 is not None else None
    except (TypeError, ValueError):
        dev_val = None
    return {"prev_close": pc, "ma20": ma, "dev20": dev_val}


def _apply_buy(book, open_pos, book_dir, date, code, qty, price, fee, order_id, log):
    """买入回填：以真实成交修正入账（换价/换量）+ fills json 修正。无需动作返回 None。"""
    fills_fp = os.path.join(book_dir, "fills_%s.json" % date)
    fills = _load_json(fills_fp) or {}
    rec = _find_unconfirmed_buy_rec(fills, code, order_id, include_priceless_race=True)
    if rec is None:
        # 语义守卫②：留痕已是 confirmed 且参数一致 ⇒ 重复事件，跳过
        if _already_confirmed_buy_rec(fills, code, qty, price):
            log("[FB] BUY %s %d股@%.4f：留痕已确认（重复事件）⇒ 跳过" % (code, qty, price))
            return None
        unresolved = [r for r in (fills.get("buys") or [])
                      if str(r.get("code")) == str(code)
                      and int(r.get("qty_placed") or 0) > 0
                      and r.get("status") not in _BAD_STATUS
                      and int(r.get("filled_qty") or 0) < int(r.get("qty_placed") or 0)]
        if unresolved:
            log("[FB] BUY %s order_id=%s 无法唯一匹配活动买单 ⇒ 不兜底加仓"
                % (code, order_id))
            return None
        # 兜底合入：找不到对应委托留痕（异常路径，如账本缺失但真实成交）——
        # 按 register_buys_to_book 同款加权合并直接入账，标 created_by 供复盘追查。
        entry = open_pos.get(code)
        picks = {str(p.get("code")): p for p in (fills.get("picks") or [])}
        if entry:
            oq = int(entry.get("qty") or 0)
            opx = float(entry.get("entry_price") or 0)
            nq = oq + qty
            merged = {**entry, "qty": nq,
                      "entry_price": round((opx * oq + price * qty) / nq, 4)}
            batch = {"entry_date": date, "qty": qty,
                     "entry_price": round(float(price), 4),
                     "prev_close": None, "ma20": None, "dev20": None}
            merged["batch_additions"] = list(merged.get("batch_additions") or []) + [batch]
            if merged.get("dev20") is None:
                merged["risk_field_missing"] = "dev20"
            open_pos[code] = merged
            log("[FB] ⚠️ BUY %s %d股@%.4f 无匹配委托留痕 ⇒ 兜底加权合并 %d→%d"
                % (code, qty, price, oq, nq))
            return {"action": "buy_merged_fallback", "code": code, "qty": qty,
                    "price": price, "detail": "无匹配留痕，加权合并 %d→%d" % (oq, nq)}
        _df = _dev_fields_from_rec({})
        _entry = {
            "entry_date": date, "entry_price": round(float(price), 4), "qty": qty,
            "dev20": _df["dev20"],
            "gap": (picks.get(code) or {}).get("gap"),
            "board": (picks.get(code) or {}).get("board", ""),
            "temp": executor._latest_sent_ma(),   # Tcombo 温度标签（同 register 口径）
            "days_held": 0, "last_check_date": None,
            "created_by": "fill_event_no_fills_rec"}
        if _entry["dev20"] is None:
            _entry["risk_field_missing"] = "dev20"
        open_pos[code] = _entry
        log("[FB] ⚠️ BUY %s %d股@%.4f 无匹配委托留痕 ⇒ 兜底新建入账" % (code, qty, price))
        return {"action": "buy_created_fallback", "code": code, "qty": qty,
                "price": price, "detail": "无匹配留痕，新建入账"}

    placed = int(rec.get("qty_placed") or 0)
    rec_px = float(rec.get("price") or 0)
    _fix_buy_fills_file(book_dir, date, code, qty, price, fee, order_id, log)

    entry = open_pos.get(code)
    if entry and placed > 0 and int(entry.get("qty") or 0) >= placed:
        # 正常路径（单线程派发 ⇒ register「挂单即入账」先于本回调）：
        # 账本里该笔委托贡献 = qty_placed @ 委托价，原地换成 成交qty @ 真实价。
        oq = int(entry.get("qty") or 0)
        opx = float(entry.get("entry_price") or 0)
        nq = oq - placed + qty
        if nq > 0:
            np_ = (opx * oq - rec_px * placed + price * qty) / nq
            entry["qty"] = nq
            entry["entry_price"] = round(np_, 4)
            if entry.get("dev20") is None:
                _df = _dev_fields_from_rec(rec)
                if str(entry.get("entry_date")) == str(date) and _df.get("dev20") is not None:
                    entry.update({"prev_close": _df["prev_close"], "ma20": _df["ma20"],
                                  "dev20": _df["dev20"]})
                    entry.pop("risk_field_missing", None)
                elif entry.get("dev20") is None:
                    entry["risk_field_missing"] = "dev20"
            log("[FB] BUY %s %d股@%.4f 入账修正：qty %d→%d，entry_price %.4f→%.4f"
                % (code, qty, price, oq, nq, opx, np_))
        else:
            open_pos.pop(code, None)
            log("[FB] BUY %s 修正后数量为 0（异常）⇒ 剔除条目" % code)
        return {"action": "buy_corrected", "code": code, "qty": qty, "price": price,
                "detail": "qty %d→%d，entry_price %.4f→%s"
                          % (oq, nq, opx, entry and entry.get("entry_price"))}
    if entry is None:
        # 回调先于 register 的异常次序（进程重启等）⇒ 直接按真实成交新建；
        # register 稍后再跑会重复计量的残差，由卖前 reconcile_book 按账户夹紧兜底。
        picks = {str(p.get("code")): p for p in (fills.get("picks") or [])}
        _df = _dev_fields_from_rec(rec)
        _entry = {
            "entry_date": date, "entry_price": round(float(price), 4), "qty": qty,
            "dev20": _df["dev20"],
            "gap": (picks.get(code) or {}).get("gap"),
            "board": (picks.get(code) or {}).get("board", ""),
            "temp": executor._latest_sent_ma(),   # Tcombo 温度标签（同 register 口径）
            "days_held": 0, "last_check_date": None,
            "created_by": "fill_event"}
        if _df["prev_close"] is not None:
            _entry["prev_close"] = _df["prev_close"]
        if _df["ma20"] is not None:
            _entry["ma20"] = _df["ma20"]
        if _entry["dev20"] is None:
            _entry["risk_field_missing"] = "dev20"
        open_pos[code] = _entry
        log("[FB] BUY %s %d股@%.4f 新建入账（回调先于 register 的异常次序）"
            % (code, qty, price))
        return {"action": "buy_created", "code": code, "qty": qty, "price": price,
                "detail": "账本无条目，按真实成交新建"}
    # entry 存在但数量 < qty_placed（账本被外部夹紧过）⇒ 数量以账户为准不动，只换价
    oq = int(entry.get("qty") or 0)
    opx = float(entry.get("entry_price") or 0)
    if oq > 0 and qty > 0:
        entry["entry_price"] = round((opx * max(0, oq - qty) + price * qty) / oq, 4)
    log("[FB] ⚠️ BUY %s 账本数量 %d < 委托量 %d（已被夹紧）⇒ 只修价不修量"
        % (code, oq, placed))
    return {"action": "buy_price_corrected", "code": code, "qty": qty, "price": price,
            "detail": "账本已被夹紧(qty=%d)，只修价" % oq}


# ════════════════════════ 拒单回填（2026-10-21） ════════════════════════

# 留痕上表示「已确认成交」的状态——拒单事件与它们矛盾 ⇒ 语义守卫跳过
_CONFIRMED_STATUS = {"filled", "filled_by_event", "filled_by_position"}


def reject_key(event: dict) -> str:
    """拒单事件唯一键（幂等锚）——side 加 REJECT_ 前缀，与同参数 fill 事件不撞键。"""
    side = str(event.get("side") or "").upper()
    return fill_key({**event, "side": "REJECT_" + side, "price": 0})


def _terminal_semantics(status, detail=""):
    """原始柜台状态 → 留痕语义；6 是待撤而非终态，绝不能进入本映射。"""
    try:
        raw = int(status)
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.fillbackfill._terminal_semantics")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None
    table = {
        4: ("rejected", "柜台拒单 status=4", "reject_confirmed_at"),
        8: ("rejected", "柜台拒单 status=8", "reject_confirmed_at"),
        5: ("cancelled", "委托已撤销 status=5", "cancel_confirmed_at"),
        12: ("expired", "委托已过期 status=12", "expire_confirmed_at"),
    }
    sem = table.get(raw)
    if sem is None:
        return None
    terminal, message, confirmed_field = sem
    if detail:
        message += " " + str(detail)
    return terminal, message, confirmed_field


def _reject_buy_fills_file(book_dir: str, date: str, code: str,
                           status, rej_detail: str, order_id: str, log,
                           filled_qty: int = 0, filled_vwap: float = 0.0, fee=None):
    """按原始状态修正买单留痕；部分成交保留，未成交余量才随终态释放。"""
    sem = _terminal_semantics(status, rej_detail)
    if sem is None:
        return None
    terminal, message, confirmed_field = sem
    fp = os.path.join(book_dir, "fills_%s.json" % date)
    fills = _load_json(fp)
    if not isinstance(fills, dict):
        return None
    rec = _find_unconfirmed_buy_rec(fills, code, order_id)
    if rec is None:
        return None
    placed = int(rec.get("qty_placed") or 0)
    filled = int(rec.get("filled_qty") or 0)
    if str(rec.get("status")) in _CONFIRMED_STATUS and placed > 0 and filled >= placed:
        log("[FB] BUY 终态 %s：留痕已全成 ⇒ 语义守卫跳过" % code)
        return None
    # 2026-11-23 买侧终态写回（P1-5 修复）：终态事件携带的**累计**成交量先落留痕。
    # 此前缺这一步 ⇒ rec.filled_qty 恒 0 ⇒ 下游回滚=booked−0 把真实成交份额随虚挂
    # 整条误删（账本少记真实持仓）。写回必须在 `_settle_buy_budget_record` 之前，
    # 让预算结算的 remaining=placed−filled 也算对（executor.py:314-319）。
    if int(filled_qty or 0) > 0:
        rec["filled_qty"] = max(int(rec.get("filled_qty") or 0), int(filled_qty))
        if filled_vwap and float(filled_vwap) > 0:
            rec["filled_price"] = float(filled_vwap)
            rec["filled_notional"] = int(rec["filled_qty"]) * float(filled_vwap)
        if fee is not None:
            rec["fee"] = fee
    rec["status"] = terminal
    rec["message"] = message
    rec[confirmed_field] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if order_id:
        rec["order_id"] = str(order_id)
    executor._settle_buy_budget_record(rec)
    try:
        summary = dict(fills.get("summary") or {})
        summary.update(executor._buys_summary(fills.get("buys") or []))
        fills["summary"] = summary
    except Exception:
        _swallow("exec.oversold_gap_confirm.fillbackfill._reject_buy_fills_file")  # 原静默吞点：计数化（P1-6 三批），行为等价
    try:
        _atomic_dump(fills, fp)
        _rep_fp = os.path.join(book_dir, "exec_report_%s.json" % date)
        _rep = _load_json(_rep_fp)
        if isinstance(_rep, dict):
            _rep["summary"] = fills.get("summary")
            _atomic_dump(_rep, _rep_fp)
    except Exception as e:
        log("[FB] ⚠️ 终态 fills 留痕落盘失败（账本照修）: %s" % e)
    _sync_existing_intent(book_dir, date, rec, log)
    return rec


def _reject_sell_fills_file(book_dir: str, date: str, code: str,
                            status, rej_detail: str, order_id: str, log,
                            matched=None) -> bool:
    """卖单部分成交后仍可进入终态：保留成交量、清余量、重算完整摘要。

    已终态同类型重放只补价费/审计；不同终态冲突由 apply_reject 事先闭锁。
    """
    sem = _terminal_semantics(status, rej_detail)
    if sem is None:
        return False
    terminal, message, confirmed_field = sem
    fills, fp, hit = matched if matched is not None else _find_sell_rec(
        book_dir, date, code, order_id)
    if hit is None:
        return False
    placed = int(hit.get("qty_placed") or 0)
    filled = int(hit.get("filled_qty") or 0)
    old_status = str(hit.get("status") or "")
    if old_status in _BAD_STATUS:
        if old_status != terminal:
            log("[FB] ⛔ SELL %s 终态冲突 %s → %s ⇒ 保持原终态"
                % (code, old_status, terminal))
            return False
        log("[FB] SELL %s 终态 %s 异时重放 ⇒ 保持终态，只累计对账/审计"
            % (code, terminal))
        return True
    if old_status in _CONFIRMED_STATUS and placed > 0 and filled >= placed:
        log("[FB] SELL 终态 %s：留痕已全成 ⇒ 语义守卫跳过" % code)
        return False
    hit["status"] = terminal
    hit["message"] = message
    hit[confirmed_field] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    hit["qty_remaining"] = 0
    if order_id:
        hit["order_id"] = str(order_id)
    try:
        _refresh_sell_summary(fills)
        _atomic_dump(fills, fp)
    except Exception as e:
        log("[FB] ⚠️ 终态 sells 留痕落盘失败: %s" % e)
    _sync_existing_intent(book_dir, date, hit, log)
    return True


def apply_reject(book_dir: str, event: dict, log=print) -> dict | None:
    """把一条委托终态事件回填：4/8→rejected、5→cancelled、12→expired，并重算 summary。
    BUY 时回滚账本虚挂份额；SELL 先按累计成交差额补账，再写终态并清剩余量。
    status=6 待撤在途，跳过且不释放。函数名为兼容既有调用保留。

    event 字段（宿主终态分支构造）：
        time / code / side∈{BUY,SELL} / qty / order_id / status(原始数字码) / rej_detail
        SELL 可另带累计 filled_qty、原始 filled_vwap、累计 fee。
    返回动作描述 dict（跳过返回 {"action": "skipped", ...}；事件非法返回 None）。
    """
    code = executor.code_of(event.get("code")) or str(event.get("code") or "")
    side = str(event.get("side") or "").upper()
    ts = str(event.get("time") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    date = ts[:10]
    try:
        qty = int(event.get("qty") or 0)
        filled_qty = int(event.get("filled_qty") or event.get("filled_volume") or 0)
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.fillbackfill.apply_reject")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None
    if not code or side not in ("BUY", "SELL") or qty <= 0 or len(date) != 10:
        return None
    if filled_qty < 0 or filled_qty > qty:
        return None
    status = event.get("status")
    rej_detail = str(event.get("rej_detail") or "")
    order_id = str(event.get("order_id") or "")
    sem = _terminal_semantics(status, rej_detail)
    if sem is None:
        return {"action": "skipped",
                "reason": "pending_cancel" if str(status) == "6" else "unsupported_status",
                "code": code, "side": side, "qty": qty}
    terminal = sem[0]

    key = reject_key({"time": ts, "code": code, "side": side, "qty": qty})

    # ── 幂等①：日志键去重 ──
    if key in _journal_keys(book_dir):
        return {"action": "skipped", "reason": "duplicate_key", "key": key,
                "code": code, "side": side}

    terminal_fill = None
    sell_match = (None, None, None)
    sell_blocked = ""
    sell_terminal_replay = False
    book = executor.load_book(book_dir)
    open_pos = book.setdefault("open", {})
    book_dirty = False

    if side == "SELL":
        # 终态必须认领活动或已终态留痕；普通 apply_fill 仍排除终态，绝不复活旧委托。
        matched = _find_sell_rec_for_terminal(book_dir, date, code, order_id)
        sell_match, sell_blocked = matched[:3], matched[3]
        rec = sell_match[2]
        if rec is not None:
            prior = int(rec.get("filled_qty") or 0)
            placed = int(rec.get("qty_placed") or 0)
            old_status = str(rec.get("status") or "")
            sell_terminal_replay = old_status in _BAD_STATUS
            if sell_terminal_replay and old_status != terminal:
                sell_blocked = "terminal_status_conflict"
            elif filled_qty > placed:
                sell_blocked = "cumulative_exceeds_placed"
            elif filled_qty < prior:
                sell_blocked = "cumulative_quantity_regression"
        if not sell_blocked and filled_qty > 0:
            try:
                filled_vwap = float(event.get("filled_vwap") or event.get("fill_vwap") or 0)
            except (TypeError, ValueError):
                filled_vwap = 0.0
            if filled_vwap > 0 and math.isfinite(filled_vwap):
                fee = event.get("fee")
                if fee is None:
                    fee = event.get("filled_commission")
                terminal_fill = _apply_sell(
                    book, open_pos, book_dir, date, code, filled_qty, filled_vwap,
                    fee, order_id, log, matched=sell_match, terminal=True)
                if isinstance(terminal_fill, dict) \
                        and terminal_fill.get("action") == "blocked":
                    sell_blocked = str(terminal_fill.get("reason") or "terminal_fill_blocked")
                if isinstance(terminal_fill, dict) \
                        and terminal_fill.get("action") in ("sell_reduced", "sell_closed"):
                    book_dirty = True
            else:
                log("[FB] ⚠️ SELL %s 终态含累计成交 %d 股但缺真实 VWAP，不编造成交价"
                    % (code, filled_qty))
        if sell_blocked:
            log("[FB] ⛔ SELL %s 终态闭锁：%s（账本/原终态不动）" % (code, sell_blocked))
            result = {"action": "skipped", "reason": sell_blocked,
                      "code": code, "side": side, "qty": qty,
                      "filled_qty": filled_qty, "order_id": order_id,
                      "detail": "SELL 终态归属/累计量校验失败，账本与原终态不动"}
        elif _reject_sell_fills_file(book_dir, date, code, status, rej_detail,
                                     order_id, log, matched=sell_match):
            _fix_sell_open_after(book_dir, date, code, open_pos, log,
                                 order_id=order_id, matched=sell_match)
            fill_action = str((terminal_fill or {}).get("action")
                              or ("already_applied" if filled_qty > 0 else "none"))
            log("[FB] SELL 终态 %s %d股：累计成交对账=%s，留痕→%s"
                % (code, qty, fill_action, terminal))
            result = {"action": "sell_" + terminal, "code": code, "qty": qty,
                      "filled_qty": filled_qty, "fill_action": fill_action,
                      "terminal_replay": sell_terminal_replay,
                      "detail": "累计成交对账=%s；卖单留痕→%s" % (fill_action, terminal)}
        else:
            result = {"action": "skipped", "reason": "semantic_guard",
                      "code": code, "side": side, "qty": qty,
                      "detail": "卖单已全成或终态语义冲突，不改账本/留痕"}
    else:
        # 2026-11-23（P1-5 修复）：买侧终态把事件携带的累计成交量/VWAP/费用透传进留痕，
        # 让下游回滚按 booked−filled 只清未成交余量（此前 filled 恒 0，真实成交被整条误删）。
        _bvwap = 0.0
        if filled_qty > 0:
            try:
                _bvwap = float(event.get("filled_vwap") or event.get("fill_vwap") or 0)
            except (TypeError, ValueError):
                _bvwap = 0.0
        rec = _reject_buy_fills_file(book_dir, date, code, status, rej_detail, order_id, log,
                                     filled_qty=filled_qty, filled_vwap=_bvwap,
                                     fee=event.get("fee"))
        if rec is None:
            result = {"action": "skipped", "reason": "semantic_guard",
                      "code": code, "side": side, "qty": qty,
                      "detail": "无匹配在途买单留痕（孤儿/手工单或已终态）"}
        else:
            placed = int(rec.get("qty_placed") or 0)
            filled = min(placed, max(0, int(rec.get("filled_qty") or 0)))
            try:
                # booked_qty 是 register 实际并入账本的委托份额：初始 submitted 通常
                # 为 qty_placed，同步 partial 则仅为 filled_qty。只能回滚其中未成交部分。
                booked = min(placed, max(0, int(rec.get("booked_qty"))))
            except (TypeError, ValueError):
                # 旧留痕没有 booked_qty，无法区分「全额虚挂后部分成交」与「同步 partial
                # 只入账真实成交」。有成交时保守按 booked=filled ⇒ 不回滚，宁可留下
                # 待对账份额也绝不删真实成交/旧仓；零成交仍按旧口径回滚 qty_placed。
                booked = filled if filled > 0 else placed
            rollback_qty = max(0, booked - filled)
            rec_px = float(rec.get("price") or 0)
            action_prefix = "buy_" + terminal
            entry = open_pos.get(code)
            if entry is None:
                # 账本已无该 code（卖前 reconcile 已夹紧）⇒ no-op，留痕已修
                log("[FB] BUY 终态 %s %d股：留痕→%s；账本已无该票"
                    "（reconcile 已夹紧）⇒ 账本 no-op" % (code, rollback_qty, terminal))
                result = {"action": action_prefix + "_book_missing", "code": code,
                          "qty": rollback_qty,
                          "detail": "留痕→%s；账本已无条目 no-op" % terminal}
            elif rollback_qty == 0:
                # 同步 partial 已只按真实成交入账，或旧留痕归属不明采用保守兼容：
                # 留痕进入终态，但账本数量与加权成本均保持不动。
                log("[FB] BUY 终态 %s：booked=%d filled=%d ⇒ 无需回滚，保留真实成交"
                    % (code, booked, filled))
                result = {"action": action_prefix + "_no_rollback", "code": code,
                          "qty": 0,
                          "detail": "booked_qty=%d，filled_qty=%d，账本不动" % (booked, filled)}
            else:
                # 只剔除实际入账份额中的未成交余量；剩余份额按原加权成本反算，
                # 保护旧持仓与已成交部分。
                oq = int(entry.get("qty") or 0)
                opx = float(entry.get("entry_price") or 0)
                nq = oq - rollback_qty
                if filled > 0 and oq <= rollback_qty:
                    # 已有真实成交，但账本数量不足以覆盖未成交余量：通常表示账户
                    # reconcile 已把账本夹紧到实际成交，或数量归属已不一致。此时再按
                    # rollback_qty 扣减/删整条会误删真实持仓；保留原账本，等待账户对账。
                    log("[FB] ⚠️ BUY 终态 %s：filled=%d，账本数量 %d <= 未成交余量 %d "
                        "（可能已 reconcile/归属不一致）⇒ 保留账本，禁止回滚，等待账户对账"
                        % (code, filled, oq, rollback_qty))
                    result = {"action": action_prefix + "_preserved_partial", "code": code,
                              "qty": 0, "rollback_suppressed_qty": rollback_qty,
                              "book_qty": oq, "filled_qty": filled,
                              "detail": "账本 %d <= 未成交余量 %d且已有成交 %d；保留账本待对账"
                                        % (oq, rollback_qty, filled)}
                elif oq < rollback_qty:
                    # 零成交异常态沿用旧行为：账本数量 < 未成交余量 ⇒ 删条目并警示。
                    book_dirty = True
                    open_pos.pop(code, None)
                    log("[FB] ⚠️ BUY 终态 %s：账本数量 %d < 未成交余量 %d（异常态）⇒ 删条目"
                        % (code, oq, rollback_qty))
                    result = {"action": action_prefix + "_removed_abnormal", "code": code,
                              "qty": rollback_qty,
                              "detail": "账本 %d < 未成交余量 %d（异常），删条目"
                                        % (oq, rollback_qty)}
                elif nq == 0:
                    book_dirty = True
                    open_pos.pop(code, None)
                    log("[FB] BUY 终态 %s %d股@%s：整条虚挂剔除"
                        % (code, rollback_qty, rec_px))
                    result = {"action": action_prefix + "_removed", "code": code,
                              "qty": rollback_qty,
                              "detail": "open %d→0，剔除条目" % oq}
                else:
                    book_dirty = True
                    remaining_notional = opx * oq - rec_px * rollback_qty
                    # 留痕仍按整笔委托价入账时，已成交部分也要换成真实成交价；
                    # 否则只回滚余量会把 partial 的真实 fill 错留成委托价。
                    if filled > 0 and rec.get("filled_price"):
                        remaining_notional += filled * (float(rec["filled_price"]) - rec_px)
                    npx = remaining_notional / nq
                    entry["qty"] = nq
                    entry["entry_price"] = round(npx, 4)
                    log("[FB] BUY 终态 %s 未成交 %d股@%.4f：账本 %d→%d，"
                        "entry_price %.4f→%.4f（保护剩余份额成本）"
                        % (code, rollback_qty, rec_px, oq, nq, opx, npx))
                    result = {"action": action_prefix + "_unweighted", "code": code,
                              "qty": rollback_qty,
                              "detail": "账本 %d→%d，entry_price %.4f→%.4f"
                                        % (oq, nq, opx, npx)}

    if book_dirty:
        _atomic_dump(book, os.path.join(book_dir, executor.BOOK_FILE))

    result["key"] = key
    reconcile_day_state(book_dir, date)
    if side == "SELL":
        try:
            sync_morning_cash_state(book_dir, date)
        except Exception as exc:
            log("[FB] ⚠️ 早盘现金终态同步失败（不虚构回款）: %s" % exc)
    _journal_append(book_dir, {**result,
                               "event": {"time": ts, "code": code, "side": side,
                                         "qty": qty, "status": status,
                                         "order_id": order_id,
                                         "filled_qty": filled_qty,
                                         "filled_vwap": (event.get("filled_vwap")
                                                         or event.get("fill_vwap")),
                                         "fee": (event.get("fee") if event.get("fee") is not None
                                                 else event.get("filled_commission")),
                                         "rej_detail": rej_detail},
                               "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    return result


def apply_cancelled(book_dir: str, date: str, code: str, order_id="", log=print):
    """补单轮 released：走同一 status=5 终态链，留痕与未成交余量回滚一次完成。

    后续宿主 apply_reject(status=5) 或进程重放只看到 cancelled 留痕，语义守卫会跳过，
    因而不会双扣；重启后 pending_from_fills 也不会让该委托复活。
    """
    date = str(date)
    code = executor.code_of(code) or str(code or "")
    order_id = str(order_id or "")
    fills = _load_json(os.path.join(book_dir, "fills_%s.json" % date)) or {}
    rec = _find_unconfirmed_buy_rec(fills, code, order_id)
    if rec is None:
        reconcile_day_state(book_dir, date)
        return {"action": "skipped", "reason": "semantic_guard", "code": code}
    result = apply_reject(book_dir, {
        "time": "%s %s" % (date, datetime.now().strftime("%H:%M:%S")),
        "code": code, "side": "BUY", "qty": int(rec.get("qty_placed") or 0),
        "status": 5, "order_id": order_id, "rej_detail": ""}, log=log)
    if isinstance(result, dict):
        result["order_id"] = order_id
    return result


def apply_race_fill(book_dir: str, date: str, code: str, qty: int,
                    price=None, order_id="", log=print):
    """撤单竞态成交回填：有价走完整成交链；无价只修真实数量，绝不编造价格。"""
    code = executor.code_of(code) or str(code or "")
    try:
        qty = int(qty or 0)
        px = float(price) if price is not None else 0.0
    except (TypeError, ValueError):
        _swallow("exec.oversold_gap_confirm.fillbackfill.apply_race_fill")  # 原静默吞点：计数化（P1-6 三批），行为等价
        return None
    if not code or qty <= 0:
        return None
    if px > 0:
        return apply_fill(book_dir, {
            "time": "%s %s" % (date, datetime.now().strftime("%H:%M:%S")),
            "code": code, "side": "BUY", "qty": qty, "price": px,
            "order_id": str(order_id or "")}, log=log)
    rec = _fix_buy_fills_file(book_dir, str(date), code, qty, None, None,
                              str(order_id or ""), log)
    reconcile_day_state(book_dir, str(date))
    if rec is None:
        return {"action": "skipped", "reason": "semantic_guard", "code": code}
    return {"action": "buy_filled_without_price", "code": code, "qty": qty,
            "order_id": str(order_id or ""), "detail": "真实成交价缺失，filled_price 保持空"}
