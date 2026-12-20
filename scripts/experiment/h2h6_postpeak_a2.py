# -*- coding: utf-8 -*-
"""H2/H6 Stage 25 A2：半预算与精确延迟一个交易日的离线对照。

只读 Stage 24 冻结信号、冻结上证日历，以及经 Stage 24 daily_manifest
SHA256 核验的本地个股日线。三臂使用同一个独立账本并各自重跑 baseline；
不读取 Stage 24 组合结果，不联网、不交易、不修改生产状态。

固定主变体：sent_ma|slope1 + [40,60)。固定顺序：
D+1 pop -> 新买 -> 14:50 到期/止损 -> EOD MTM（本实验无 B 减仓）。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
AUTO_DIR = ROOT / "execution" / "auto"
for _path in (str(ROOT), str(AUTO_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from core.cost_model import FEE_BUY_STOCK, FEE_SELL_STOCK  # noqa: E402
from oversold_gap_confirm.executor import layered_exit_params  # noqa: E402

AS_OF = "2026-12-04"
CAPITAL = 330218.75
DAILY_BUDGET = 400000.0
SINGLE_BUDGET = 100000.0
HALF_SINGLE_BUDGET = 50000.0
HEADROOM = 0.95
LOT = 100
DEEP_DEV20 = -0.07
GATE_KEY = "sent_ma|slope1"
ZONE = "mid60"
ARMS = ("baseline", "A2a_half_entry", "A2b_delay_one_session")
LAYERS = ("long", "recent")
STAGE24_DIR = ROOT / "t_io" / "validation" / "h2h6_postpeak_ab"
FROZEN_CALENDAR = STAGE24_DIR / "inputs" / "index_sh000001.json"
DAILY_DIR = ROOT / "t_io" / "cache" / "daily_kline"
OUT_DIR = ROOT / "t_io" / "validation" / "h2h6_postpeak_a2"


class InputIntegrityError(RuntimeError):
    """冻结输入缺失、越界或 SHA 与 Stage 24 manifest 不一致。"""


@dataclass(frozen=True)
class LedgerConfig:
    capital: float = CAPITAL
    daily_budget: float = DAILY_BUDGET
    single_budget: float = SINGLE_BUDGET
    half_single_budget: float = HALF_SINGLE_BUDGET
    headroom: float = HEADROOM
    lot: int = LOT


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
    tmp.replace(path)


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def rel_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def number(value):
    """仅有限正数是有效价格/额度；0、NaN、inf 均无效。"""
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def temperature(value):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def zone_ok(value, zone: str = ZONE) -> bool:
    """唯一主温区 [40,60)，NA 不触发。"""
    if zone != ZONE:
        raise ValueError(f"A2 只允许主温区 {ZONE}: {zone}")
    value = temperature(value)
    return value is not None and 40.0 <= value < 60.0


def primary_trigger(sig: dict) -> bool:
    """只读取预注册 sent_ma|slope1，并用原 EOD 温度检查 [40,60)。"""
    gate = (sig.get("gates") or {}).get(GATE_KEY) or {}
    return bool(gate.get("trigger")) and zone_ok(gate.get("value"))


def validate_primary_gate(sig: dict) -> None:
    gates = sig.get("gates") or {}
    if GATE_KEY not in gates:
        raise InputIntegrityError(f"缺少唯一主变体 {GATE_KEY}: {source_signal_id(sig)}")
    gate = gates[GATE_KEY]
    if gate.get("field") not in (None, "sent_ma") or gate.get("variant") not in (None, "slope1"):
        raise InputIntegrityError(f"主变体字段漂移: {source_signal_id(sig)}")
    by_zone = gate.get("trigger_by_zone")
    if by_zone is not None and ZONE in by_zone:
        if bool(by_zone[ZONE]) != primary_trigger(sig):
            raise InputIntegrityError(f"主变体温区标记不一致: {source_signal_id(sig)}")


def source_signal_id(sig: dict) -> str:
    return f"{sig.get('entry_date')}|{sig.get('code')}"


def floor_lot(cap: float, price: float, lot: int = LOT) -> int:
    cap, price = number(cap), number(price)
    if cap is None or price is None or lot <= 0:
        return 0
    return max(0, int(math.floor(cap / price / lot + 1e-12)) * lot)


def buy_cap(triggered: bool, daily_left: float, cash: float,
            config: LedgerConfig = LedgerConfig(), arm: str = "baseline") -> float:
    """A2a 只降低 single_cap；不得把 min 后的最终可用预算再减半。"""
    single = (config.half_single_budget
              if arm == "A2a_half_entry" and triggered else config.single_budget)
    return max(0.0, min(single, daily_left, cash * config.headroom))


def normalize_signals(frozen: list) -> list:
    """保留原信号属性，只缩减到本实验唯一 gate，并建立不可覆盖的来源 ID。"""
    out, seen = [], set()
    for ordinal, raw in enumerate(frozen):
        validate_primary_gate(raw)
        code = str(raw.get("code") or "")
        day = str(raw.get("entry_date") or "")[:10]
        price = number(raw.get("entry_price"))
        if len(code) != 6 or not code.isdigit() or len(day) != 10 or price is None:
            raise InputIntegrityError(f"非法冻结信号: ordinal={ordinal}")
        sid = f"{day}|{code}"
        if sid in seen:
            raise InputIntegrityError(f"冻结 source_signal_id 重复: {sid}")
        seen.add(sid)
        rec = {k: deepcopy(v) for k, v in raw.items() if k != "gates"}
        rec["gates"] = {GATE_KEY: deepcopy(raw["gates"][GATE_KEY])}
        rec.update({
            "source_ordinal": ordinal,
            "source_signal_id": sid,
            "execution_signal_id": f"{sid}|original",
            "original_entry_date": day,
            "original_entry_price": price,
            "entry_date": day,
            "entry_price": price,
            "entry_price_source": "stage24_frozen_original",
            "delayed": False,
            "delay_sessions": 0,
            "primary_trigger": primary_trigger(raw),
        })
        out.append(rec)
    return out


def _exclusion(sig: dict, reason: str, event_date: str,
               intended_entry_date: str | None, detail: str) -> dict:
    return {
        "source_signal_id": sig["source_signal_id"],
        "execution_signal_id": sig.get("execution_signal_id"),
        "code": sig["code"],
        "reason": reason,
        "event_date": event_date,
        "original_entry_date": sig["original_entry_date"],
        "original_entry_price": sig["original_entry_price"],
        "intended_entry_date": intended_entry_date,
        "prod_temp": sig.get("prod_temp"),
        "dev20": sig.get("dev20"),
        "gap": sig.get("gap"),
        "primary_trigger": bool(sig.get("primary_trigger")),
        "detail": detail,
    }


def build_arm_signals(originals: list, bars: dict, calendar: list, arm: str) -> tuple[list, list]:
    """构造三臂信号；A2b 对触发源只平移一次，缺精确次日 open 即剔除。"""
    if arm not in ARMS:
        raise ValueError(arm)
    transformed = [deepcopy(s) for s in originals]
    exclusions = []
    if arm == "A2a_half_entry":
        for rec in transformed:
            rec["single_cap"] = (HALF_SINGLE_BUDGET if rec["primary_trigger"]
                                 else SINGLE_BUDGET)
        return transformed, exclusions
    if arm == "baseline":
        for rec in transformed:
            rec["single_cap"] = SINGLE_BUDGET
        return transformed, exclusions

    cal_pos = {day: i for i, day in enumerate(calendar)}
    delayed_rows = []
    for rec in transformed:
        rec["single_cap"] = SINGLE_BUDGET
        if not rec["primary_trigger"]:
            delayed_rows.append(rec)
            continue
        original_day = rec["original_entry_date"]
        i = cal_pos.get(original_day)
        if i is None:
            exclusions.append(_exclusion(rec, "original_entry_not_in_calendar", original_day,
                                         None, "原入场日不在冻结市场日历"))
            continue
        if i + 1 >= len(calendar) or calendar[i + 1] > AS_OF:
            exclusions.append(_exclusion(rec, "right_boundary_no_next_session", original_day,
                                         None, "确切下一市场交易日不存在或超过 AS_OF；不得继续找更晚日期"))
            continue
        next_day = calendar[i + 1]
        bar = (bars.get(rec["code"]) or {}).get(next_day)
        next_open = number((bar or {}).get("open"))
        if next_open is None:
            exclusions.append(_exclusion(rec, "missing_next_session_open", next_day,
                                         next_day, "仅接受确切下一交易日有效 open；不得用收盘或更晚日期替代"))
            continue
        # 只改实际执行日期和价格；所有原始字段与来源 ID 均保留。
        rec["entry_date"] = next_day
        rec["entry_price"] = next_open
        rec["entry_price_source"] = "verified_daily_open_exact_next_session"
        rec["delayed"] = True
        rec["delay_sessions"] = 1
        rec["execution_signal_id"] = f"{rec['source_signal_id']}|delayed1"
        delayed_rows.append(rec)

    # 同码同执行日：未平移原信号优先，延迟项 collision_skip；不得覆盖来源 ID。
    grouped = defaultdict(list)
    for rec in delayed_rows:
        grouped[(rec["entry_date"], rec["code"])].append(rec)
    accepted = []
    for (day, code), rows in grouped.items():
        originals_here = [r for r in rows if not r["delayed"]]
        delayed_here = [r for r in rows if r["delayed"]]
        if len(originals_here) > 1:
            raise InputIntegrityError(f"同码同日多个未平移源: {day}|{code}")
        if originals_here:
            accepted.extend(originals_here)
            for rec in delayed_here:
                exclusions.append(_exclusion(
                    rec, "collision_skip", day, day,
                    f"未平移原信号 {originals_here[0]['source_signal_id']} 优先"))
        else:
            accepted.extend(delayed_here)
    accepted.sort(key=entry_sort_key)
    exclusions.sort(key=lambda r: (r["event_date"], r["code"], r["source_signal_id"]))
    return accepted, exclusions


def entry_sort_key(sig: dict):
    """保持冻结排名口径；空 gap 最后，同码时未平移项优先。"""
    gap = sig.get("gap")
    gap = float(gap) if isinstance(gap, (int, float)) and math.isfinite(float(gap)) else None
    return (sig["entry_date"], -(gap if gap is not None else -math.inf), sig["code"],
            1 if sig.get("delayed") else 0, sig["source_signal_id"])


def max_drawdown(equity: list, initial: float = CAPITAL) -> float:
    peak, mdd = initial, 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            mdd = max(mdd, 1.0 - value / peak)
    return mdd


def simulate_portfolio(signals: list, bars: dict, calendar: list, arm: str,
                       start_date: str | None = None, end_date: str = AS_OF,
                       original_count: int | None = None,
                       triggered_original_count: int | None = None,
                       exclusions: list | None = None,
                       config: LedgerConfig = LedgerConfig()) -> dict:
    """三臂共用的修正现金账本；当日新买数量永不在当日卖出。"""
    if arm not in ARMS:
        raise ValueError(arm)
    exclusions = deepcopy(exclusions or [])
    if not signals and start_date is None:
        raise ValueError("空信号也必须显式提供共同 start_date")
    if start_date is None:
        start_date = min(s["original_entry_date"] for s in signals)
    if start_date not in calendar or end_date not in calendar:
        raise ValueError("共同起止日期必须都在冻结日历")
    sim_days = [d for d in calendar if start_date <= d <= end_date]
    if not sim_days or sim_days[0] != start_date or sim_days[-1] != end_date:
        raise ValueError("共同窗口不连续或起止顺序错误")
    cal_pos = {d: i for i, d in enumerate(calendar)}
    day_signals = defaultdict(list)
    for sig in signals:
        day_signals[sig["entry_date"]].append(sig)
    for rows in day_signals.values():
        rows.sort(key=entry_sort_key)
    exclusions_by_day = defaultdict(list)
    for rec in exclusions:
        exclusions_by_day[rec["event_date"]].append(rec)

    all_source_ids = {s["source_signal_id"] for s in signals}
    all_source_ids.update(e["source_signal_id"] for e in exclusions)
    if original_count is None:
        original_count = len(all_source_ids)
    if triggered_original_count is None:
        triggered_ids = {s["source_signal_id"] for s in signals if s.get("primary_trigger")}
        triggered_ids.update(e["source_signal_id"] for e in exclusions if e.get("primary_trigger"))
        triggered_original_count = len(triggered_ids)

    cash = float(config.capital)
    open_pos = {}
    daily, events, roundtrips = [], [], []
    counts = Counter()
    notional_buy = notional_sell = fee_buy_total = fee_sell_total = 0.0

    def sell(code, requested_qty, price, day, reason):
        nonlocal cash, notional_sell, fee_sell_total
        rec = open_pos.get(code)
        px = number(price)
        if rec is None or px is None:
            counts["sell_not_executed"] += 1
            return False
        old_qty = int(rec["qty"])
        today_buy = int(rec["today_buy_qty"])
        sellable = max(0, old_qty - today_buy)
        qty = min(int(requested_qty), sellable)
        if requested_qty > sellable:
            counts["sell_t1_limited"] += 1
            counts["t1_locked_qty"] += int(requested_qty) - sellable
        if qty <= 0:
            counts["sell_t1_fully_locked"] += 1
            return False
        gross = qty * px
        fee = gross * FEE_SELL_STOCK
        allocated_cost = rec["invested_cost"] * qty / old_qty
        pnl = gross - fee - allocated_cost
        cash += gross - fee
        notional_sell += gross
        fee_sell_total += fee
        rec["qty"] -= qty
        rec["invested_cost"] -= allocated_cost
        rec["total_sell_qty"] += qty
        rec["total_sell_gross"] += gross
        rec["total_sell_fee"] += fee
        rec["realized_net_pnl"] += pnl
        event = {
            "date": day, "code": code, "side": "SELL", "qty": qty,
            "requested_qty": int(requested_qty), "price": px, "gross": gross, "fee": fee,
            "reason": reason, "net_pnl_allocated": pnl,
            "position_qty_before": old_qty, "today_buy_qty": today_buy,
            "sellable_qty_before": sellable,
            "remaining_qty": rec["qty"], "remaining_today_buy_qty": rec["today_buy_qty"],
            "position_entry_date": rec["entry_date"],
            "position_entry_price_weighted": rec["entry_price"],
            "prod_temp": rec.get("prod_temp"), "dev20": rec.get("dev20"),
            "source_signal_ids": list(rec["source_signal_ids"]),
        }
        events.append(event)
        counts[f"sell_{reason}"] += 1
        if rec["qty"] == 0:
            complete_pnl = (rec["total_sell_gross"] - rec["total_sell_fee"]
                            - rec["total_buy_gross"] - rec["total_buy_fee"])
            roundtrips.append({
                "code": code, "entry_date": rec["entry_date"],
                "last_entry_date": rec["last_entry_date"], "exit_date": day,
                "reason": reason, "holding_sessions": cal_pos[day] - cal_pos[rec["entry_date"]],
                "buy_qty": rec["total_buy_qty"], "sell_qty": rec["total_sell_qty"],
                "buy_gross": rec["total_buy_gross"], "sell_gross": rec["total_sell_gross"],
                "buy_fee": rec["total_buy_fee"], "sell_fee": rec["total_sell_fee"],
                "net_pnl": complete_pnl,
                "average_buy_price": rec["total_buy_gross"] / rec["total_buy_qty"],
                "average_sell_price": rec["total_sell_gross"] / rec["total_sell_qty"],
                "prod_temp": rec.get("prod_temp"), "dev20": rec.get("dev20"),
                "source_signal_ids": list(rec["source_signal_ids"]),
                "execution_signal_ids": list(rec["execution_signal_ids"]),
            })
            open_pos.pop(code, None)
        return True

    for day in sim_days:
        # 新的一天开始前，昨日买入已全部转为可卖；随后记录 today_buy_qty。
        for rec in open_pos.values():
            rec["today_buy_qty"] = 0

        # ① D+1 pop；先于新买，因此同日先卖后买可以使用实际回款。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None:
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            bar = (bars.get(code) or {}).get(day)
            if age != 1 or bar is None:
                continue
            pop = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))[0]
            target = rec["entry_price"] * (1.0 + pop)
            if bar["open"] >= target or bar["high"] >= target:
                sell(code, rec["qty"], bar["open"] if bar["open"] >= target else target,
                     day, "pop_sell")

        # ② 新买。先记录转换剔除，再按固定排序消耗毛额日预算。
        daily_left = float(config.daily_budget)
        day_buy_gross = day_sell_gross = 0.0
        for exc in exclusions_by_day.get(day, []):
            events.append({"date": day, "code": exc["code"], "side": "EXCLUDED",
                           "reason": exc["reason"], "qty": 0,
                           "source_signal_id": exc["source_signal_id"],
                           "execution_signal_id": exc.get("execution_signal_id"),
                           "original_entry_date": exc["original_entry_date"],
                           "original_entry_price": exc["original_entry_price"]})
            counts[f"excluded_{exc['reason']}"] += 1
        for sig in day_signals.get(day, []):
            code, px = sig["code"], number(sig["entry_price"])
            counts["engine_candidates"] += 1
            old = open_pos.get(code)
            if old is not None and old["entry_date"] == day:
                counts["buy_duplicate_same_day"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": "duplicate_same_day", "qty": 0,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            if px is None or daily_left <= 0:
                reason = "invalid_price" if px is None else "daily_budget_exhausted"
                counts[f"buy_{reason}"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": reason, "qty": 0,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            triggered = bool(sig.get("primary_trigger"))
            single_cap = (config.half_single_budget if arm == "A2a_half_entry" and triggered
                          else config.single_budget)
            cap = buy_cap(triggered, daily_left, cash, config, arm)
            qty = floor_lot(cap, px, config.lot)
            while qty >= config.lot and qty * px * (1.0 + FEE_BUY_STOCK) > cash + 1e-8:
                qty -= config.lot
            if qty < config.lot:
                counts["buy_below_lot_or_cash"] += 1
                events.append({"date": day, "code": code, "side": "BUY_SKIP",
                               "reason": "below_lot_or_cash", "qty": 0, "price": px,
                               "single_cap": single_cap, "cap": cap,
                               "daily_left": daily_left, "cash": cash,
                               "source_signal_id": sig["source_signal_id"]})
                continue
            gross = qty * px
            fee = gross * FEE_BUY_STOCK
            cash -= gross + fee
            if cash < -1e-6:
                raise AssertionError("cash overdraft")
            cash = max(0.0, cash)
            daily_left -= gross
            notional_buy += gross
            fee_buy_total += fee
            day_buy_gross += gross
            counts["executed_entries"] += 1
            if triggered:
                counts["triggered_executed_entries"] += 1
            event = {
                "date": day, "code": code, "side": "BUY", "qty": qty,
                "price": px, "gross": gross, "fee": fee, "reason": "osc_entry",
                "single_cap": single_cap, "cap": cap, "daily_left_after": daily_left,
                "primary_trigger": triggered, "delayed": bool(sig.get("delayed")),
                "delay_sessions": int(sig.get("delay_sessions") or 0),
                "source_signal_id": sig["source_signal_id"],
                "execution_signal_id": sig["execution_signal_id"],
                "original_entry_date": sig["original_entry_date"],
                "original_entry_price": sig["original_entry_price"],
                "prod_temp": sig.get("prod_temp"), "dev20": sig.get("dev20"),
                "gap": sig.get("gap"),
            }
            if old is None:
                rec = {
                    "entry_date": day, "last_entry_date": day,
                    "original_entry_date": sig["original_entry_date"],
                    "entry_price": px, "qty": qty, "today_buy_qty": qty,
                    "dev20": sig.get("dev20"), "prod_temp": sig.get("prod_temp"),
                    "board": sig.get("board"), "invested_cost": gross + fee,
                    "last_price": px, "total_buy_qty": qty,
                    "total_buy_gross": gross, "total_buy_fee": fee,
                    "total_sell_qty": 0, "total_sell_gross": 0.0, "total_sell_fee": 0.0,
                    "realized_net_pnl": 0.0,
                    "source_signal_ids": [sig["source_signal_id"]],
                    "execution_signal_ids": [sig["execution_signal_id"]],
                }
                open_pos[code] = rec
            else:
                # 合并仓保留首次日期/温度/dev20；仅数量和加权价格/成本增加。
                new_qty = old["qty"] + qty
                old["entry_price"] = (old["entry_price"] * old["qty"] + px * qty) / new_qty
                old["qty"] = new_qty
                old["today_buy_qty"] += qty
                old["invested_cost"] += gross + fee
                old["last_price"] = px
                old["last_entry_date"] = day
                old["total_buy_qty"] += qty
                old["total_buy_gross"] += gross
                old["total_buy_fee"] += fee
                if sig["source_signal_id"] not in old["source_signal_ids"]:
                    old["source_signal_ids"].append(sig["source_signal_id"])
                if sig["execution_signal_id"] not in old["execution_signal_ids"]:
                    old["execution_signal_ids"].append(sig["execution_signal_id"])
                rec = old
            event["position_qty_after"] = rec["qty"]
            event["today_buy_qty_after"] = rec["today_buy_qty"]
            events.append(event)

        # ③ 14:50 到期优先、止损其次；卖出量最多 qty-today_buy_qty。
        for code in sorted(list(open_pos)):
            rec = open_pos.get(code)
            if rec is None:
                continue
            bar = (bars.get(code) or {}).get(day)
            if bar is None:
                counts["exit_bar_missing_keep_open"] += 1
                continue
            age = cal_pos[day] - cal_pos[rec["entry_date"]]
            _pop, hold, stop, universal = layered_exit_params(rec.get("prod_temp"), pop_targets=(0.02, 0.03, 0.05))
            deep = rec.get("dev20") is not None and rec["dev20"] < DEEP_DEV20
            if age >= hold:
                sell(code, rec["qty"], bar["close"], day, "horizon_expired")
            elif (universal or deep) and bar["close"] < rec["entry_price"] * (1.0 - stop):
                sell(code, rec["qty"], bar["close"], day, "sl5_deep")

        # ④ EOD MTM；缺 bar 保持开放，仅沿用最后已有价，不伪造退出。
        market_value = 0.0
        for code, rec in open_pos.items():
            bar = (bars.get(code) or {}).get(day)
            if bar is not None:
                rec["last_price"] = bar["close"]
            else:
                counts["eod_stale_price_marks"] += 1
            market_value += rec["qty"] * rec["last_price"] * (1.0 - FEE_SELL_STOCK)
        equity = cash + market_value
        day_sell_gross = sum(e.get("gross", 0.0) for e in events
                             if e["date"] == day and e["side"] == "SELL")
        daily.append({
            "date": day, "cash": cash, "market_value_net": market_value, "equity": equity,
            "open_positions": len(open_pos),
            "today_buy_qty": sum(int(r["today_buy_qty"]) for r in open_pos.values()),
            "sellable_qty_eod": sum(max(0, int(r["qty"]) - int(r["today_buy_qty"]))
                                      for r in open_pos.values()),
            "daily_buy_gross": day_buy_gross, "daily_sell_gross": day_sell_gross,
            "daily_budget_left_after_buys": daily_left,
            "excluded_events": len(exclusions_by_day.get(day, [])),
        })

    equities = [row["equity"] for row in daily]
    final_equity = equities[-1] if equities else config.capital
    exposures = [(row["market_value_net"] / row["equity"] if row["equity"] > 0 else 0.0)
                 for row in daily]
    tail_positions = [{
        "code": code, "entry_date": rec["entry_date"], "last_entry_date": rec["last_entry_date"],
        "qty": rec["qty"], "today_buy_qty": rec["today_buy_qty"],
        "last_price": rec["last_price"], "prod_temp": rec.get("prod_temp"),
        "dev20": rec.get("dev20"), "source_signal_ids": list(rec["source_signal_ids"]),
        "execution_signal_ids": list(rec["execution_signal_ids"]),
        "censored": True, "censor_date": end_date,
    } for code, rec in sorted(open_pos.items())]
    expired = [r for r in roundtrips if r["reason"] == "horizon_expired"]
    summary = {
        "arm": arm, "gate_key": GATE_KEY, "zone": ZONE,
        "window": {"start": start_date, "end": end_date, "sessions": len(sim_days)},
        "initial_capital": config.capital, "final_equity": final_equity,
        "net_pnl": final_equity - config.capital,
        "net_return_pct": (final_equity / config.capital - 1.0) * 100.0,
        "max_drawdown_pct": max_drawdown(equities, config.capital) * 100.0,
        "mean_exposure_pct": statistics.mean(exposures) * 100.0 if exposures else 0.0,
        "max_exposure_pct": max(exposures) * 100.0 if exposures else 0.0,
        "buy_notional": notional_buy, "sell_notional": notional_sell,
        "buy_fees": fee_buy_total, "sell_fees": fee_sell_total,
        "total_fees": fee_buy_total + fee_sell_total,
        "two_sided_half_turnover": (notional_buy + notional_sell) / (2.0 * config.capital),
        "two_sided_half_turnover_pct": ((notional_buy + notional_sell)
                                         / (2.0 * config.capital) * 100.0),
        "original_selected_signals": original_count,
        "engine_candidates_after_transform": counts["engine_candidates"],
        "excluded_signals": len(exclusions),
        "exclusion_reasons": dict(Counter(e["reason"] for e in exclusions)),
        "executed_entries": counts["executed_entries"],
        "entry_execution_rate_pct": (100.0 * counts["executed_entries"] / original_count
                                     if original_count else None),
        "execution_rate_denominator": original_count,
        "triggered_original_signals": triggered_original_count,
        "triggered_executed_entries": counts["triggered_executed_entries"],
        "triggered_execution_rate_pct": (100.0 * counts["triggered_executed_entries"]
                                          / triggered_original_count
                                          if triggered_original_count else None),
        "independent_original_entry_days": len({s["original_entry_date"] for s in signals}
                                                | {e["original_entry_date"] for e in exclusions}),
        "actual_buy_days": len({e["date"] for e in events if e["side"] == "BUY"}),
        "complete_roundtrips": len(roundtrips), "tail_censored": len(open_pos),
        "tail_censored_qty": sum(int(r["qty"]) for r in open_pos.values()),
        "pop_count": sum(r["reason"] == "pop_sell" for r in roundtrips),
        "horizon_expired_count": len(expired),
        "horizon_expired_loss_count": sum(r["net_pnl"] < 0 for r in expired),
        "counts": dict(counts),
    }
    return {"summary": summary, "daily": daily, "events": events,
            "roundtrips": roundtrips, "tail_positions": tail_positions}


def metric_delta(base: dict, arm: dict) -> dict:
    return {
        "net_pnl_delta": arm["net_pnl"] - base["net_pnl"],
        "net_return_delta_pp": arm["net_return_pct"] - base["net_return_pct"],
        "mdd_delta_pp": arm["max_drawdown_pct"] - base["max_drawdown_pct"],
        "mdd_improvement_pp": base["max_drawdown_pct"] - arm["max_drawdown_pct"],
        "mean_exposure_delta_pp": arm["mean_exposure_pct"] - base["mean_exposure_pct"],
        "turnover_delta": arm["two_sided_half_turnover"] - base["two_sided_half_turnover"],
        "execution_rate_delta_pp": ((arm["entry_execution_rate_pct"] or 0.0)
                                    - (base["entry_execution_rate_pct"] or 0.0)),
        "complete_roundtrips_delta": arm["complete_roundtrips"] - base["complete_roundtrips"],
        "tail_censored_delta": arm["tail_censored"] - base["tail_censored"],
        "net_improved": arm["net_pnl"] > base["net_pnl"] + 1e-8,
        "mdd_not_worse": arm["max_drawdown_pct"] <= base["max_drawdown_pct"] + 1e-8,
    }


def parse_daily_payload(payload: dict, as_of: str = AS_OF) -> tuple[list, dict]:
    forming = {str(x)[:10] for x in (payload.get("forming") or [])}
    rows, by_date = [], {}
    for raw in payload.get("rows") or []:
        day = str((raw or {}).get("date") or "")[:10]
        if len(day) != 10 or day in forming or day > as_of or day in by_date:
            continue
        values = {key: number(raw.get(key)) for key in ("open", "high", "low", "close")}
        if any(value is None for value in values.values()):
            continue
        row = {"date": day, **values}
        rows.append(row)
        by_date[day] = row
    rows.sort(key=lambda r: r["date"])
    return rows, by_date


def load_verified_daily(code: str, manifest_entry: dict) -> tuple[dict, dict]:
    """先固定路径并核验原始字节 SHA，再从同一份字节解析日线。"""
    rel = Path(str(manifest_entry.get("path") or ""))
    if rel.is_absolute():
        raise InputIntegrityError(f"日线路径必须相对工作区: {code}")
    path = (ROOT / rel).resolve()
    expected = (DAILY_DIR / f"{code}.json").resolve()
    if path != expected:
        raise InputIntegrityError(f"日线路径越界或代码不一致: {code}: {path}")
    if not path.exists():
        raise InputIntegrityError(f"manifest 日线缺失: {code}")
    payload = path.read_bytes()
    actual_sha = sha256_bytes(payload)
    if actual_sha != manifest_entry.get("sha256") or len(payload) != manifest_entry.get("bytes"):
        raise InputIntegrityError(f"日线 SHA/字节数核验失败: {code}")
    rows, by_date = parse_daily_payload(json.loads(payload.decode("utf-8")))
    if not rows:
        raise InputIntegrityError(f"日线无有效行: {code}")
    actual = {
        "code": code, "path": rel_path(path), "bytes": len(payload),
        "expected_sha256": manifest_entry["sha256"], "actual_sha256": actual_sha,
        "sha_verified": True, "saved_at": manifest_entry.get("saved_at"),
        "manifest_first": manifest_entry.get("first"), "manifest_last": manifest_entry.get("last"),
        "actual_first": rows[0]["date"], "actual_last": rows[-1]["date"],
        "manifest_valid_rows": manifest_entry.get("valid_rows"), "actual_valid_rows": len(rows),
    }
    for key in ("first", "last", "valid_rows"):
        manifest_key = {"first": "first", "last": "last", "valid_rows": "valid_rows"}[key]
        actual_key = {"first": "actual_first", "last": "actual_last",
                      "valid_rows": "actual_valid_rows"}[key]
        if manifest_entry.get(manifest_key) != actual[actual_key]:
            raise InputIntegrityError(f"日线元数据核验失败: {code}:{key}")
    return by_date, actual


def load_layer(layer: str, calendar: list) -> dict:
    if layer not in LAYERS:
        raise ValueError(layer)
    signal_path = STAGE24_DIR / f"signals_{layer}.json"
    manifest_path = STAGE24_DIR / f"daily_manifest_{layer}.json"
    originals = normalize_signals(read_json(signal_path))
    daily_manifest = read_json(manifest_path)
    bars, daily_files = {}, {}
    for code in sorted({s["code"] for s in originals}):
        if code not in daily_manifest:
            raise InputIntegrityError(f"{layer} 日线 manifest 缺码: {code}")
        bars[code], daily_files[code] = load_verified_daily(code, daily_manifest[code])
    return {
        "layer": layer, "originals": originals, "bars": bars,
        "source_files": {
            "signals": {"path": rel_path(signal_path), "bytes": signal_path.stat().st_size,
                        "sha256": sha256(signal_path)},
            "daily_manifest": {"path": rel_path(manifest_path), "bytes": manifest_path.stat().st_size,
                               "sha256": sha256(manifest_path)},
        },
        "daily_files": daily_files,
        "window": {"start": min(s["original_entry_date"] for s in originals), "end": AS_OF},
    }


def evidence_status(triggered_count: int) -> str:
    return "triggered_offline_evidence" if triggered_count > 0 else "no_evidence_zero_trigger"


def run_layer(data: dict, calendar: list) -> tuple[dict, dict, dict]:
    layer, originals, bars = data["layer"], data["originals"], data["bars"]
    window = data["window"]
    original_count = len(originals)
    trigger_count = sum(bool(s["primary_trigger"]) for s in originals)
    arm_results, arm_signals, arm_exclusions = {}, {}, {}
    for arm in ARMS:
        transformed, exclusions = build_arm_signals(originals, bars, calendar, arm)
        result = simulate_portfolio(
            transformed, bars, calendar, arm, start_date=window["start"], end_date=window["end"],
            original_count=original_count, triggered_original_count=trigger_count,
            exclusions=exclusions)
        result["summary"]["evidence_status"] = evidence_status(trigger_count)
        result["summary"]["production_gate"] = False
        arm_results[arm] = result
        arm_signals[arm] = transformed
        arm_exclusions[arm] = exclusions
    base = arm_results["baseline"]["summary"]
    deltas = {arm: metric_delta(base, arm_results[arm]["summary"])
              for arm in ARMS if arm != "baseline"}
    status = evidence_status(trigger_count)
    arm_doc = {
        "schema": 1, "layer": layer, "gate_key": GATE_KEY, "zone": ZONE,
        "window": window, "original_signal_count": original_count,
        "primary_trigger_count": trigger_count, "evidence_status": status,
        "evidence_note": ("近期主变体零触发，只能标记无证据；Δ仅为相同输入下的机械零差，不能写成有效"
                          if trigger_count == 0 else "仅离线代理证据，不能替代生产全管线验证"),
        "production_gate": False,
        "arms": arm_results,
        "deltas": deltas,
        "accounting_order": "D+1 pop → 新买 → 14:50到期/止损 → EOD MTM；无B减仓",
        "baseline_note": "本脚本使用修正T+1账本独立重跑，未读取或混比Stage 24旧baseline",
    }
    signal_doc = {
        "schema": 1, "layer": layer, "gate_key": GATE_KEY, "zone": ZONE,
        "original_count": original_count, "primary_trigger_count": trigger_count,
        "originals": originals, "arms": arm_signals,
    }
    exclusion_doc = {
        "schema": 1, "layer": layer,
        "counts": {arm: len(arm_exclusions[arm]) for arm in ARMS},
        "by_reason": {arm: dict(Counter(e["reason"] for e in arm_exclusions[arm]))
                      for arm in ARMS},
        "records": arm_exclusions,
    }
    return arm_doc, signal_doc, exclusion_doc


def input_manifest(layers: dict, calendar_meta: dict, started: float) -> dict:
    return {
        "schema": 1, "as_of": AS_OF, "created_at": datetime.now().isoformat(timespec="seconds"),
        "offline_only": True, "network_access": False, "production_gate": False,
        "gate_key": GATE_KEY, "zone": ZONE, "arms": list(ARMS),
        "calendar": calendar_meta,
        "layers": {layer: {"source_files": data["source_files"],
                           "daily_policy": "仅读取信号所需且经daily_manifest SHA256核验的本地日线",
                           "daily_files": data["daily_files"]}
                   for layer, data in layers.items()},
        "code_versions": {
            rel: {"path": rel, "bytes": (ROOT / rel).stat().st_size,
                  "sha256": sha256(ROOT / rel)}
            for rel in ("scripts/experiment/h2h6_postpeak_a2.py",
                        "tests/phase3/test_h2h6_postpeak_a2.py",
                        "core/cost_model.py",
                        "execution/auto/oversold_gap_confirm/executor.py")
        },
        "stage24_portfolio_results_read": False,
        "elapsed_seconds_before_simulation": time.time() - started,
    }


def structure_audit(layers: dict, calendar: list) -> dict:
    """落盘后重读结构与关键会计约束；任何失败均明确写入 issues。"""
    issues, checks = [], []

    def check(condition: bool, name: str, detail=""):
        checks.append({"name": name, "passed": bool(condition), "detail": detail})
        if not condition:
            issues.append(f"{name}: {detail}")

    summary = read_json(OUT_DIR / "summary.json")
    manifest = read_json(OUT_DIR / "input_manifest.json")
    check(summary.get("production_gate") is False, "summary_production_gate_false")
    check(manifest.get("stage24_portfolio_results_read") is False, "old_baseline_not_read")
    cal_pos = {day: i for i, day in enumerate(calendar)}
    for layer in LAYERS:
        arms_doc = read_json(OUT_DIR / f"arms_{layer}.json")
        signals_doc = read_json(OUT_DIR / f"signals_{layer}.json")
        exclusions_doc = read_json(OUT_DIR / f"exclusions_{layer}.json")
        check(arms_doc.get("gate_key") == GATE_KEY and arms_doc.get("zone") == ZONE,
              f"{layer}_primary_variant_unique")
        check(tuple(arms_doc.get("arms") or {}) == ARMS, f"{layer}_exact_three_arms")
        check(arms_doc.get("production_gate") is False, f"{layer}_production_gate_false")
        check(len(signals_doc.get("originals") or []) == arms_doc.get("original_signal_count"),
              f"{layer}_original_count")
        expected_days = [d for d in calendar if arms_doc["window"]["start"] <= d <= arms_doc["window"]["end"]]
        common_dates = None
        for arm in ARMS:
            result = arms_doc["arms"][arm]
            s = result["summary"]
            dates = [r["date"] for r in result["daily"]]
            if common_dates is None:
                common_dates = dates
            check(dates == expected_days and dates == common_dates,
                  f"{layer}_{arm}_common_window", f"{dates[:1]}..{dates[-1:]} n={len(dates)}")
            check(all(r["cash"] >= -1e-6 for r in result["daily"]), f"{layer}_{arm}_cash_nonnegative")
            check(all(abs(r["equity"] - r["cash"] - r["market_value_net"]) < 1e-6
                      for r in result["daily"]), f"{layer}_{arm}_equity_identity")
            buys = [e for e in result["events"] if e["side"] == "BUY"]
            sells = [e for e in result["events"] if e["side"] == "SELL"]
            check(all(e["qty"] % LOT == 0 and abs(e["fee"] - e["gross"] * FEE_BUY_STOCK) < 1e-7
                      for e in buys), f"{layer}_{arm}_buy_lot_fee")
            check(all(abs(e["fee"] - e["gross"] * FEE_SELL_STOCK) < 1e-7 for e in sells),
                  f"{layer}_{arm}_sell_fee")
            check(all(e["qty"] <= e["sellable_qty_before"]
                      and e["sellable_qty_before"] == e["position_qty_before"] - e["today_buy_qty"]
                      for e in sells), f"{layer}_{arm}_t1_sell_bound")
            turnover = (sum(e["gross"] for e in buys) + sum(e["gross"] for e in sells)) / (2 * CAPITAL)
            check(abs(turnover - s["two_sided_half_turnover"]) < 1e-9,
                  f"{layer}_{arm}_turnover")
            check(s["execution_rate_denominator"] == arms_doc["original_signal_count"]
                  and s["executed_entries"] == len(buys), f"{layer}_{arm}_execution_denominator")
            check(s["complete_roundtrips"] == len(result["roundtrips"])
                  and s["tail_censored"] == len(result["tail_positions"]),
                  f"{layer}_{arm}_roundtrip_censor_counts")
            check(all(s["window"][key] == arms_doc["window"][key] for key in ("start", "end"))
                  and s["window"]["sessions"] == len(expected_days),
                  f"{layer}_{arm}_summary_window")
        a2b_signals = signals_doc["arms"]["A2b_delay_one_session"]
        delayed = [s for s in a2b_signals if s.get("delayed")]
        check(all(s["delay_sessions"] == 1
                  and cal_pos.get(s["entry_date"], -999) == cal_pos.get(s["original_entry_date"], -999) + 1
                  and s["entry_price_source"] == "verified_daily_open_exact_next_session"
                  and s["source_signal_id"] == f"{s['original_entry_date']}|{s['code']}"
                  for s in delayed), f"{layer}_delay_exactly_once")
        # 用已核验的同一份本地 bar 再核对延迟 open，而非仅检查字段名。
        check(all(abs(s["entry_price"] - layers[layer]["bars"][s["code"]][s["entry_date"]]["open"]) < 1e-12
                  for s in delayed), f"{layer}_delayed_open_exact")
        collision_records = [e for e in exclusions_doc["records"]["A2b_delay_one_session"]
                             if e["reason"] == "collision_skip"]
        unshifted_keys = {(s["entry_date"], s["code"]) for s in a2b_signals if not s.get("delayed")}
        check(all((e["event_date"], e["code"]) in unshifted_keys for e in collision_records),
              f"{layer}_collision_original_priority")
        if arms_doc["primary_trigger_count"] == 0:
            check(arms_doc["evidence_status"] == "no_evidence_zero_trigger"
                  and all(arms_doc["arms"][a]["summary"]["evidence_status"] == "no_evidence_zero_trigger"
                          for a in ARMS), f"{layer}_zero_trigger_no_evidence")
    # 输入在回测完成后再次按 SHA 核验，防止运行期间漂移。
    input_ok = True
    for layer in LAYERS:
        for code, meta in manifest["layers"][layer]["daily_files"].items():
            path = ROOT / meta["path"]
            if not path.exists() or sha256(path) != meta["actual_sha256"]:
                input_ok = False
                issues.append(f"post_run_input_sha:{layer}:{code}")
    check(input_ok, "post_run_daily_sha_reverified")
    artifact_files = ["summary.json", "input_manifest.json"]
    for layer in LAYERS:
        artifact_files.extend([f"arms_{layer}.json", f"signals_{layer}.json",
                               f"exclusions_{layer}.json"])
    return {
        "schema": 1, "as_of": AS_OF, "passed": not issues, "issues": issues,
        "checks": checks, "check_count": len(checks),
        "production_gate": False,
        "artifacts": {name: {"path": rel_path(OUT_DIR / name), "sha256": sha256(OUT_DIR / name),
                             "bytes": (OUT_DIR / name).stat().st_size} for name in artifact_files},
        "notes": [
            "三臂均为本脚本修正T+1账本重跑；未与Stage 24旧baseline混比",
            "卖单逐笔满足 qty <= position_qty_before - today_buy_qty",
            "延迟仅为精确下一冻结交易日，open 与SHA核验日线逐项一致",
            "近期零触发只标无证据；离线审计不构成生产放行",
        ],
    }


def main() -> dict:
    started = time.time()
    sys.stdout.reconfigure(encoding="utf-8")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    calendar_payload = FROZEN_CALENDAR.read_bytes()
    calendar_rows, _ = parse_daily_payload(json.loads(calendar_payload.decode("utf-8")))
    calendar = [r["date"] for r in calendar_rows]
    if not calendar or calendar[-1] != AS_OF or len(calendar) != len(set(calendar)):
        raise InputIntegrityError("冻结指数日历未覆盖 AS_OF 或日期重复")
    calendar_meta = {
        "path": rel_path(FROZEN_CALENDAR), "bytes": len(calendar_payload),
        "sha256": sha256_bytes(calendar_payload), "first": calendar[0], "last": calendar[-1],
        "valid_rows": len(calendar), "frozen_stage24_copy": True,
    }
    print("[1/4] 读取冻结信号并逐码核验日线 SHA256")
    layers = {layer: load_layer(layer, calendar) for layer in LAYERS}
    manifest = input_manifest(layers, calendar_meta, started)
    write_json(OUT_DIR / "input_manifest.json", manifest)

    layer_summaries = {}
    for index, layer in enumerate(LAYERS, start=2):
        data = layers[layer]
        print(f"[{index}/4] {layer}: 原始 {len(data['originals'])}，"
              f"触发 {sum(s['primary_trigger'] for s in data['originals'])}，运行三臂")
        arms_doc, signals_doc, exclusion_doc = run_layer(data, calendar)
        write_json(OUT_DIR / f"signals_{layer}.json", signals_doc)
        write_json(OUT_DIR / f"arms_{layer}.json", arms_doc)
        write_json(OUT_DIR / f"exclusions_{layer}.json", exclusion_doc)
        layer_summaries[layer] = {
            "window": arms_doc["window"],
            "original_signals": arms_doc["original_signal_count"],
            "primary_trigger_count": arms_doc["primary_trigger_count"],
            "independent_original_entry_days": len({s["original_entry_date"] for s in data["originals"]}),
            "evidence_status": arms_doc["evidence_status"],
            "evidence_note": arms_doc["evidence_note"],
            "arms": {arm: arms_doc["arms"][arm]["summary"] for arm in ARMS},
            "deltas": arms_doc["deltas"],
            "exclusions": exclusion_doc["counts"],
            "production_gate": False,
        }
        for arm in ARMS:
            s = arms_doc["arms"][arm]["summary"]
            print(f"  {arm:22s} PnL={s['net_pnl']:+.2f} Ret={s['net_return_pct']:+.4f}% "
                  f"MDD={s['max_drawdown_pct']:.4f}% Exec={s['executed_entries']}/"
                  f"{s['execution_rate_denominator']} RT={s['complete_roundtrips']} "
                  f"Tail={s['tail_censored']}")

    summary = {
        "schema": 1, "as_of": AS_OF, "generated_at": datetime.now().isoformat(timespec="seconds"),
        "production_gate": False,
        "production_gate_reason": "仅冻结日线代理离线对照；近期主变体零触发且无长期分钟/VWAP全管线证据",
        "gate_key": GATE_KEY, "zone": ZONE, "arms": list(ARMS),
        "parameters": {
            "capital": CAPITAL, "daily_budget_gross": DAILY_BUDGET,
            "single_budget": SINGLE_BUDGET, "a2a_triggered_single_budget": HALF_SINGLE_BUDGET,
            "cash_headroom": HEADROOM, "lot": LOT,
            "fee_buy": FEE_BUY_STOCK, "fee_sell": FEE_SELL_STOCK,
            "fee_source": "core.cost_model", "minimum_commission_5": False,
            "turnover_definition": "(buy_gross+sell_gross)/(2*CAPITAL)",
            "execution_rate_denominator": "各层Stage 24原始入选信号数，剔除/碰撞不缩小分母",
        },
        "accounting_order": "D+1 pop → 新买 → 14:50到期/止损 → EOD MTM（无B减仓）",
        "t1_rule": "每个合并仓逐日记录today_buy_qty；任何当日卖出最多qty-today_buy_qty",
        "delay_rule": "仅触发源向下一冻结市场交易日平移一次，以该日有效open；缺价/越界剔除，不找更晚日/不用收盘",
        "collision_rule": "同码同执行日未平移原信号优先，延迟项collision_skip，来源ID不覆盖",
        "baseline_note": "三臂固定共同起止日期，baseline由修正账本独立重跑，不读取旧组合结果",
        "layers": layer_summaries,
        "limitations": [
            "长期为Stage 24冻结日线代理信号，不是10:00分钟/VWAP全管线复刻",
            "近期真实入选沿用Stage 24冻结参考价；A2b延迟价是次日日线open代理",
            "未完整建模涨跌停、停牌和盘口流动性；缺退出bar保持开放",
            "合并仓保留首次日期/温度/dev20并采用加权价；当日新买不可卖",
            "费用不含5元最低佣金，小额A2a交易可能低估真实费用",
            "尾部开放样本仅计MTM/MDD和尾部删失，不混入完整往返",
            "production_gate=false；近期零触发为无证据，不得写成有效或无效策略结论",
        ],
        "outputs": {
            "input_manifest": "input_manifest.json", "integrity_audit": "integrity_audit.json",
            "layers": {layer: {"signals": f"signals_{layer}.json", "arms": f"arms_{layer}.json",
                               "exclusions": f"exclusions_{layer}.json"} for layer in LAYERS},
        },
        "elapsed_seconds": time.time() - started,
    }
    write_json(OUT_DIR / "summary.json", summary)
    print("[4/4] 落盘后结构、T+1、延迟open与输入SHA审计")
    audit = structure_audit(layers, calendar)
    write_json(OUT_DIR / "integrity_audit.json", audit)
    if not audit["passed"]:
        raise RuntimeError(f"结构审计失败: {audit['issues'][:10]}")
    print(f"完成，审计 {audit['check_count']} 项通过；产物 {OUT_DIR}")
    return summary


if __name__ == "__main__":
    main()
