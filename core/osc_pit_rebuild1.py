# -*- coding: utf-8 -*-
"""OSC-PIT-REBUILD-1 · 研究验证底座（纯研究模块，**不被生产运行时导入**）。

定位（2026-12-26 任务书 `doc/research/2026-12-26_OSC-PIT-REBUILD-1_研究验证体系重构任务书_DeepSeek.md`）：
  重建 OSC 研究的 PIT 数据切面、生产规则适配层、Manifest/身份指纹、样本状态/删失、
  费用单位、统计 estimand、机制臂、组合仿真与对账。**只产研究证据，不调整生产。**

硬纪律（测试 `tests/phase3/test_osc_pit_rebuild1*.py` 验证）：
  1. 选股（10:00）只读 as_of 及以前数据；top4 冻结后才允许读未来路径。
  2. 未闭合/缺数据不写 0，不静默删除；状态 ∈ selected/resolved/open_censored/
     missing_data/no_fill/rejected_before_selection。
  3. 生产规则一律调用生产纯函数（decision.evaluate / executor.layered_exit_params /
     executor.build_morning_sell_plan / executor.build_sell_plan / executor.build_buy_plan /
     executor._days_held_by_calendar），研究侧不复制买卖判断。
  4. 缺 VWAP 或必要分钟路径只能标 proxy_replay，production_ready=false。
  5. 费用从 core.cost_model 单一真源换算；显式携带 %/bp 单位，并建模 5 元最低佣金。
  6. 研究输出只写调用方传入的 run 目录（不得写 t_io/state、生产账本/缓存）。
"""
from __future__ import annotations

import bisect
import csv
import hashlib
import json
import math
import os
import platform
import random
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from pathlib import Path

from core import cost_model

# ═════════════════════════════ 配置 ═════════════════════════════

DEFAULT_CONFIG = {
    "version_id": "osc-pit-rebuild-1-fix2-v1",
    "prereg_id": "osc-pit-rebuild-1-fix2-prereg-v1",
    "fix1_version": "osc-pit-rebuild-1-fix2-v1",
    "natural_forward_min_closed_trades": 50,
    "natural_forward_min_entry_days": 30,
    "start_date": "2026-07-01",
    "end_date": "2026-12-25",
    "mature_end": "2026-12-18",
    "top_n": 4,
    "board_top_n": 5,
    "lu_threshold": 0.095,
    "gap_cap": 0.08,
    "seed": 20261226,
    "bootstrap_iters": 4000,
    "block_days": 5,
    "extra_cost_bp_grid": [0.0, 10.0, 20.0, 40.0, 62.172, 100.0],
    "economic_threshold_net_pct": 0.20,      # 预注册经济门槛：扣费后逐笔均值 ≥ +0.20%
    "slippage_bp": 10.0,                     # 组合仿真单边滑点假设（bp）
    "portfolio_initial_cash": 500000.0,
    "single_budget": 100000.0,
    "daily_budget": 400000.0,
    "cash_headroom": 0.95,
    "min_lot": 100,
    "pullback_pct": 0.005,                   # B3 10:00 后回踩限价：10:00 收盘 × (1−0.5%)
    "match_max_dev20_diff": 0.01,
    "match_max_gap_diff": 0.01,
    "arms": ["B0_baseline", "B1_fixed_d1_1000", "B2_matched_control",
             "B3_pullback_limit", "B4_period_decomp"],
    "oos_blocks": [
        ["block_1", "2026-07-01", "2026-08-31"],
        ["block_2", "2026-09-01", "2026-10-16"],
        ["block_3", "2026-10-19", "2026-11-30"],
        ["block_4", "2026-12-01", "2026-12-25"],
    ],
    "min_commission_sensitivity_notionals": [10000.0, 30000.0, 50000.0, 100000.0],
}

FINAL_STATUS_READY = "RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW"
FINAL_STATUS_PASS_PENDING = "RESEARCH_PASS_PENDING_FORWARD"
FINAL_STATUS_BLOCKED = "BLOCKED_DATA"
FINAL_STATUS_FAIL = "FAIL_IMPLEMENTATION"

SELECTED = "selected"
RESOLVED = "resolved"
OPEN_CENSORED = "open_censored"
MISSING_DATA = "missing_data"
NO_FILL = "no_fill"
REJECTED = "rejected_before_selection"

_ARTIFACTS = (
    "run_manifest.json", "preregistration.json", "source_inventory.csv",
    "data_quality.csv", "selection_log.csv", "trades.csv", "returns_by_period.csv",
    "statistics.json", "version_comparability.csv", "portfolio_reconciliation.csv",
    "mechanism_results.csv", "oos_results.json", "summary.json",
    "deterministic_digest.txt", "test_results.txt", "decision.md",
    # FIX1/F5 新增组合与机制逐笔审计产物
    "portfolio_daily.csv", "portfolio_fills.csv", "portfolio_closed_trades.csv",
    "portfolio_no_fill.csv", "portfolio_open_positions.csv", "portfolio_summary.json",
    "mechanism_trades.csv",
    # FIX1/F2/F3/F6 新增
    "execution_sensitivity.csv", "paired_mechanism_stats.json", "recovery_gate.json",
    "regression_results.txt", "fix_acceptance_matrix.md", "frozen_input_manifest.json",
)

TRADE_FIELDS = [
    "date", "code", "name", "board", "rank", "prev_date", "prev_close", "ma20", "dev20",
    "open", "high", "low", "entry", "vwap", "vwap_source", "bar_source", "gap10", "open_gap",
    "data_grade", "production_ready", "degrade_reasons", "temp", "temp_source",
    "freeze_digest", "selection_rank", "pool_source", "price_pit_pass", "universe_pit_pass",
    "universe_source_path", "universe_source_sha256", "universe_visible_time",
    "universe_na_reason", "watchlist_source_path", "watchlist_sha256",
    "watchlist_visible_time", "watchlist_na_reason",
    "board_map_source_path", "board_map_sha256",
    "board_map_visible_time", "board_map_na_reason",
    "exit_date", "exit_price", "exit_reason", "exit_leg", "held_days", "halt_days",
    "missing_reason", "missing_date", "gross_ret_pct", "ret_net_pct", "fee_buy_pct",
    "fee_sell_pct", "morning_plan_reasons", "close_plan_reasons", "status",
]
RETURNS_BY_PERIOD_FIELDS = [
    "date", "code", "exit_date", "exit_reason", "status", "entry_1000", "d0_close",
    "d1_open", "d1_1000", "exit_price",
    "r_d0_after10_pct", "r_overnight_pct", "r_d1_morning_pct", "r_residual_multi_day_pct",
    "contrib_d0_after10_pct", "contrib_overnight_pct", "contrib_d1_morning_pct",
    "contrib_residual_pct", "gross_ret_pct", "compounded_components_gross_pct",
    "multiplicative_gross_reconciled", "net_ret_pct", "fee_drag_pct", "additive_sum_pct",
    "additive_net_residual_pct", "additive_net_reconciled", "reconciled",
    "d0_close_source", "d1_open_source", "d1_1000_source",
]
MECH_TRADE_FIELDS = [
    "arm_id", "date", "code", "status", "entry", "exit_date", "exit_price",
    "exit_reason", "ret_net_pct", "fee_drag_pct", "no_fill_reason",
    "opportunity_cost_pct", "match_id", "pool_source", "proxy_flag",
]
PORTFOLIO_DAILY_FIELDS = [
    "date", "cash", "market_value", "equity", "daily_return_pct", "drawdown_pct",
    "realized_pnl_cum_yuan", "unrealized_pnl_yuan", "fees_today_yuan", "n_positions",
    "n_fills_buy", "n_fills_sell", "sell_blocked_events", "no_fill_today",
    "missing_marks", "missing_intraday_positions", "data_status",
]
PORTFOLIO_FILL_FIELDS = [
    "seq", "date", "code", "side", "qty", "price", "price_ref", "notional", "fee",
    "cash_after", "position_qty_after", "reason", "exit_leg", "price_source",
]
PORTFOLIO_CLOSED_FIELDS = [
    "code", "entry_date", "exit_date", "qty", "entry_fill_price", "exit_fill_price",
    "buy_notional", "sell_notional", "buy_fee", "sell_fee", "pnl_yuan", "ret_net_pct",
    "holding_days", "exit_reason", "exit_leg",
]
PORTFOLIO_NOFILL_FIELDS = [
    "date", "code", "reason", "opportunity_cost_ret_pct", "opportunity_cost_source",
]
PORTFOLIO_OPEN_FIELDS = [
    "code", "qty", "entry_date", "entry_fill_price", "cost_gross", "entry_fee",
    "last_close", "market_value", "unrealized_pnl_yuan", "unrealized_pct", "board",
    "censored_reason",
]
EXEC_SENS_FIELDS = [
    "scenario", "description", "n_selected", "n_entry_filled_estimate", "n_no_fill",
    "n_resolved", "n_missing_data", "n_open_censored", "resolved_share_pct",
    "trade_weighted_mean_net_pct", "trade_weighted_ci95_low", "trade_weighted_ci95_high",
    "daily_equal_mean_net_pct", "daily_equal_ci95_low", "daily_equal_ci95_high",
    "portfolio_total_return_pct", "portfolio_max_drawdown_pct",
    "portfolio_n_closed_trades", "portfolio_no_fill_count",
    "n_one_price_still_no_fill", "n_flipped_from_no_fill",
    "n_one_price_low_high_close", "n_low_lt_high_close",
    "delta_trade_weighted_mean_pct_vs_S0", "delta_portfolio_total_return_pct_vs_S0",
    "note",
]


# ═════════════════════════════ 生产纯函数适配 ═════════════════════════════

_EXEC_AUTO = str(Path(__file__).resolve().parents[1] / "execution" / "auto")


def production_modules():
    """返回 (decision, executor, prescreen) —— 只读引用生产模块（不改生产）。"""
    if _EXEC_AUTO not in sys.path:
        sys.path.append(_EXEC_AUTO)
    from oversold_gap_confirm import decision, executor, prescreen  # noqa: PLC0415
    return decision, executor, prescreen


def call_production_evaluate(prev_close, ma20, bars, board=None, top_n=4, gap_cap=0.08):
    """薄适配：直接调用生产 `decision.evaluate`（不复制任何判定）。"""
    dec, _exec, _pre = production_modules()
    return dec.evaluate(prev_close, ma20, bars, board=board,
                        allowed_boards=None, top_n=top_n, gap_cap=gap_cap)


def call_production_morning_plan(book_open, morning_highs, today):
    """薄适配：直接调用生产 `executor.build_morning_sell_plan`（tcombo 生产默认）。"""
    _dec, executor, _pre = production_modules()
    d = executor.DEFAULTS
    return executor.build_morning_sell_plan(
        book_open, morning_highs, today,
        target_pct=float(d["pop_target_pct"]), tcombo=bool(d["tcombo"]),
        pop_targets=(d["pop_target_weak"], d["pop_target_mid"], d["pop_target_hot"]))


def call_production_close_plan(book_open, prices, today):
    """薄适配：直接调用生产 `executor.build_sell_plan`（tcombo 生产默认）。"""
    _dec, executor, _pre = production_modules()
    d = executor.DEFAULTS
    return executor.build_sell_plan(
        book_open, prices, today,
        hold_days=int(d["hold_days"]), stop_pct=float(d["stop_pct"]),
        deep_dev20=float(d["stop_deep_dev20"]), tcombo=bool(d["tcombo"]))


def call_production_buy_plan(picks, positions, cash_budget, single_budget,
                             min_lot=100, cash_headroom=0.95):
    """薄适配：直接调用生产 `executor.build_buy_plan`（整手/预算/现金截断）。"""
    _dec, executor, _pre = production_modules()
    return executor.build_buy_plan(picks, positions, cash_budget, single_budget,
                                   min_lot=min_lot, cash_headroom=cash_headroom)


def call_production_layered_params(temp):
    _dec, executor, _pre = production_modules()
    return executor.layered_exit_params(temp)


# ═════════════════════════════ 费用单位（D5） ═════════════════════════════

def fee_rates(venue: str = "stock") -> dict:
    """费用单一真源 → 显式单位字段（decimal / pct / bp）。"""
    fee_s, fee_b = cost_model.fees(venue)
    rt = cost_model.round_trip(venue)
    return {
        "venue": venue,
        "source": "core/cost_model.py",
        "fee_buy_decimal": float(fee_b),
        "fee_sell_decimal": float(fee_s),
        "fee_buy_pct": float(fee_b) * 100.0,
        "fee_sell_pct": float(fee_s) * 100.0,
        "fee_buy_bp": float(fee_b) * 10000.0,
        "fee_sell_bp": float(fee_s) * 10000.0,
        "round_trip_decimal": float(rt),
        "round_trip_pct": float(rt) * 100.0,
        "round_trip_bp": float(rt) * 10000.0,
        "min_commission_yuan": 5.0,
        "lot_size": 100,
        "note": "0.0000954=0.00954%=0.954bp; 0.0005954=0.05954%=5.954bp; 往返=0.06908%=6.908bp",
    }


def fee_yuan(notional: float, side: str, min_commission: float = 5.0) -> float:
    """按笔费用（元）：佣金 max(额×万0.854, 5 元) + 过户费 0.001% + 卖出印花税 0.05%。"""
    n = float(notional)
    if not (math.isfinite(n) and n > 0):
        return 0.0
    side_u = str(side).upper()
    commission = max(n * cost_model.COMMISSION, float(min_commission))
    transfer = n * cost_model.TRANSFER_FEE
    stamp = n * cost_model.STAMP_TAX_SELL if side_u == "SELL" else 0.0
    return float(commission + transfer + stamp)


def min_commission_round_trip_pct(notional: float) -> dict:
    """单笔规模名义金额下的往返费率（含 5 元最低佣金）。"""
    n = float(notional)
    buy_fee = fee_yuan(n, "BUY")
    sell_fee = fee_yuan(n, "SELL")
    total = buy_fee + sell_fee
    return {
        "notional_yuan": n,
        "buy_fee_yuan": round(buy_fee, 6),
        "sell_fee_yuan": round(sell_fee, 6),
        "round_trip_fee_yuan": round(total, 6),
        "round_trip_pct": round(total / n * 100.0, 6) if n > 0 else None,
        "round_trip_bp": round(total / n * 10000.0, 4) if n > 0 else None,
        "min_commission_active": bool(n * cost_model.COMMISSION < 5.0),
    }


def net_return_pct(buy: float, sell: float, venue: str = "stock",
                   extra_roundtrip_bp: float = 0.0) -> float:
    """费后单笔收益率（%）。比例费率走 cost_model.leg_pnl（与生产同构）。"""
    fee_s, fee_b = cost_model.fees(venue)
    return float(cost_model.leg_pnl("long", float(buy), float(sell),
                                    fee_s=fee_s, fee_b=fee_b)) - float(extra_roundtrip_bp) / 100.0


def net_return_pct_with_fees(buy: float, sell: float, qty: int,
                             venue: str = "stock", min_commission: float = 5.0,
                             slippage_bp: float = 0.0) -> dict:
    """按笔真实费用（含 5 元最低佣金、整手 qty、可选滑点）计算收益率与费用。"""
    q = int(qty)
    buy_px = float(buy)
    sell_px = float(sell)
    if slippage_bp:
        buy_px = round(buy_px * (1.0 + float(slippage_bp) / 10000.0), 2)
        sell_px = round(sell_px * (1.0 - float(slippage_bp) / 10000.0), 2)
    buy_notional = buy_px * q
    sell_notional = sell_px * q
    bf = fee_yuan(buy_notional, "BUY", min_commission)
    sf = fee_yuan(sell_notional, "SELL", min_commission)
    pnl = sell_notional - sf - buy_notional - bf
    return {
        "qty": q, "buy_px": buy_px, "sell_px": sell_px,
        "buy_notional": buy_notional, "sell_notional": sell_notional,
        "buy_fee": bf, "sell_fee": sf, "pnl_yuan": pnl,
        "ret_pct": pnl / buy_notional * 100.0 if buy_notional > 0 else None,
    }


# ═════════════════════════════ 价格限制 / 整手 / 棒工具 ═════════════════════════════

def price_limit_ratio(code: str, name: str = "") -> float:
    c = str(code or "")
    nm = str(name or "").upper()
    if "ST" in nm:
        return 0.05
    if c.startswith(("300", "301", "688", "689")):
        return 0.20
    if c.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def _round_cent(px: float, up: bool = False) -> float:
    d = Decimal(str(float(px)))
    return float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP if up else ROUND_DOWN))


def limit_up_price(prev_close: float, code: str, name: str = "") -> float:
    return _round_cent(float(prev_close) * (1.0 + price_limit_ratio(code, name)), up=True)


def limit_down_price(prev_close: float, code: str, name: str = "") -> float:
    return _round_cent(float(prev_close) * (1.0 - price_limit_ratio(code, name)), up=True)


def locked_limit_up(bar: dict, prev_close: float, code: str, name: str = "") -> bool:
    """10:00 棒封死涨停（low==high==close 且 close≈涨停价）→ 买不进（no_fill）。"""
    try:
        lo = float(bar.get("low")); hi = float(bar.get("high")); cl = float(bar.get("close"))
        pc = float(prev_close)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in (lo, hi, cl, pc)) or pc <= 0:
        return False
    lu = limit_up_price(pc, code, name)
    return abs(hi - cl) < 1e-9 and cl >= lu - 0.005


def locked_limit_down_1000(view_row: dict, prev_close: float, code: str, name: str = "") -> bool:
    try:
        lo = float(view_row.get("l1000")); hi = float(view_row.get("h1000")); cl = float(view_row.get("c1000"))
        pc = float(prev_close)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in (lo, hi, cl, pc)) or pc <= 0:
        return False
    ld = limit_down_price(pc, code, name)
    return abs(lo - hi) < 1e-9 and abs(lo - cl) < 1e-9 and cl <= ld + 0.005


def locked_limit_down_close(view_row: dict, prev_close: float, code: str, name: str = "") -> bool:
    try:
        lo = float(view_row.get("l")); hi = float(view_row.get("h")); cl = float(view_row.get("c"))
        pc = float(prev_close)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(x) for x in (lo, hi, cl, pc)) or pc <= 0:
        return False
    ld = limit_down_price(pc, code, name)
    return abs(lo - hi) < 1e-9 and abs(lo - cl) < 1e-9 and cl <= ld + 0.005


def floor_lot(cap: float, price: float, lot: int = 100) -> int:
    """金额/参考价/整手全部向下取整（与生产 build_buy_plan 同口径）。"""
    try:
        cap_d = Decimal(str(cap)); px_d = Decimal(str(price)); lot_d = Decimal(int(lot))
    except Exception:
        return 0
    if px_d <= 0 or lot_d <= 0 or cap_d <= 0:
        return 0
    lots = (cap_d / px_d / lot_d).to_integral_value(rounding=ROUND_DOWN)
    return max(0, int(lots * lot_d))


# ═════════════════════════════ 数据等级（P0.6） ═════════════════════════════

_EXACT_VWAP_SOURCES = {"amount_volume", "production_snapshot"}


def grade_execution_data(vwap_source: str, path_resolution: str,
                         exit_price_source: str) -> dict:
    """研究数据等级：只有精确 VWAP + 1min 路径 + 1min 成交价才 production_ready。"""
    degrade = []
    if vwap_source not in _EXACT_VWAP_SOURCES:
        degrade.append("missing_amount_vwap(vwap_source=%s)" % vwap_source)
    if path_resolution != "1min":
        degrade.append("minute_path_not_1min(resolution=%s)" % path_resolution)
    if exit_price_source != "1min":
        degrade.append("exit_price_not_1min(source=%s)" % exit_price_source)
    ready = len(degrade) == 0
    return {
        "data_grade": "production_grade" if ready else "proxy_replay",
        "production_ready": bool(ready),
        "degrade_reasons": degrade,
    }


# ═════════════════════════════ 日线 / 分钟数据准备 ═════════════════════════════

def prepare_daily(daily: dict) -> dict:
    """daily: {code: [(date, o, h, l, c, v), ...]}（可乱序）→ 排序/切片索引。"""
    out = {}
    for code, rows in (daily or {}).items():
        rr = sorted([r for r in rows if r and r[0]], key=lambda r: r[0])
        if not rr:
            continue
        dates = [r[0] for r in rr]
        rows_f = []
        for r in rr:
            try:
                rows_f.append((float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                               float(r[5]) if r[5] is not None else 0.0))
            except (TypeError, ValueError, IndexError):
                rows_f.append((math.nan, math.nan, math.nan, math.nan, 0.0))
        closes = [x[3] for x in rows_f]
        day_map = {d: rows_f[i] for i, d in enumerate(dates)}
        out[str(code)] = {"dates": dates, "rows": rows_f, "closes": closes, "by_date": day_map}
    return out


def prev_trading_day(calendar, date):
    i = bisect.bisect_left(calendar, str(date))
    if i <= 0 or i >= len(calendar) or calendar[i] != str(date):
        # 允许 date 不在日历（如周末）：取严格 < date 的最后一天
        j = bisect.bisect_left(calendar, str(date)) - 1
        return calendar[j] if j >= 0 else None
    return calendar[i - 1]


def pit_daily_slice(prep_code: dict, date: str, calendar) -> dict:
    """as-of 切片：严格只取 < date 的完整日线，并校验昨收新鲜度（D 日数据不可见）。"""
    expected_prev = prev_trading_day(calendar, date)
    if not prep_code:
        return {"ok": False, "reason": "no_daily"}
    dates = prep_code["dates"]
    idx = bisect.bisect_left(dates, str(date))
    if idx <= 0:
        return {"ok": False, "reason": "no_history"}
    if expected_prev is None:
        return {"ok": False, "reason": "no_prev_calendar"}
    if dates[idx - 1] != expected_prev:
        return {"ok": False, "reason": "stale_prev_close",
                "last_date": dates[idx - 1], "expected_prev": expected_prev}
    if idx < 20:
        return {"ok": False, "reason": "insufficient_history", "n": idx}
    closes = prep_code["closes"]
    prev_close = closes[idx - 1]
    prev_prev_close = closes[idx - 2]
    if not (math.isfinite(prev_close) and prev_close > 0 and math.isfinite(prev_prev_close) and prev_prev_close > 0):
        return {"ok": False, "reason": "invalid_price"}
    ma20 = sum(closes[idx - 20:idx]) / 20.0
    return {"ok": True, "prev_close": float(prev_close),
            "prev_prev_close": float(prev_prev_close), "ma20": float(ma20),
            "prev_date": expected_prev, "dev20": float(prev_close / ma20 - 1.0)}


def hot_boards_as_of(date: str, daily_prep: dict, boards: dict, calendar,
                     board_top_n: int = 5, lu_threshold: float = 0.095) -> set:
    """D 日 10:00 可见的板块热度：只用 D−1 及之前的日线现算（与生产 prescreen 同口径）。"""
    expected_prev = prev_trading_day(calendar, date)
    if expected_prev is None:
        return set()
    lu = Counter()
    for code, prep in daily_prep.items():
        board = boards.get(code)
        if not board:
            continue
        dates = prep["dates"]
        idx = bisect.bisect_left(dates, str(date))
        if idx < 2 or dates[idx - 1] != expected_prev:
            continue
        c1 = prep["closes"][idx - 1]; c0 = prep["closes"][idx - 2]
        if c0 > 0 and c1 > 0 and (c1 / c0 - 1.0) >= float(lu_threshold):
            lu[board] += 1
    ranked = sorted(lu.items(), key=lambda kv: (-kv[1], kv[0]))
    return {b for b, n in ranked[:int(board_top_n)] if n > 0}


def build_pit_pool(date: str, calendar, daily_prep: dict, boards: dict,
                   board_top_n: int = 5, lu_threshold: float = 0.095) -> tuple:
    """as-of D−1 重建生产盘前候选池（复刻 prescreen 纯逻辑，不读 D 日及以后数据）。"""
    expected_prev = prev_trading_day(calendar, date)
    stats = Counter()
    if expected_prev is None:
        return {}, {"reason": "no_prev_calendar"}
    fresh = {}
    hot_counts = Counter()
    for code, prep in daily_prep.items():
        board = boards.get(code)
        if not board:
            continue
        dates = prep["dates"]
        idx = bisect.bisect_left(dates, str(date))
        if idx <= 0:
            stats["no_history"] += 1
            continue
        if dates[idx - 1] != expected_prev:
            stats["stale_prev_close"] += 1
            continue
        if idx < 20:
            stats["insufficient_history"] += 1
            continue
        c1 = prep["closes"][idx - 1]; c0 = prep["closes"][idx - 2]
        if not (math.isfinite(c1) and c1 > 0 and math.isfinite(c0) and c0 > 0):
            stats["invalid_price"] += 1
            continue
        fresh[code] = idx
        if (c1 / c0 - 1.0) >= float(lu_threshold):
            hot_counts[board] += 1
    ranked = sorted(hot_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    hot = {b for b, n in ranked[:int(board_top_n)] if n > 0}
    stats["fresh"] = len(fresh)
    stats["hot_boards"] = "|".join(sorted(hot))
    pool = {}
    for code, idx in fresh.items():
        board = boards[code]
        if board not in hot:
            continue
        closes = daily_prep[code]["closes"]
        prev_close = float(closes[idx - 1])
        ma20 = sum(closes[idx - 20:idx]) / 20.0
        if not (prev_close > 0 and prev_close < ma20):
            continue
        pool[code] = {
            "prev_close": prev_close, "ma20": float(ma20), "board": board,
            "dev20": float(prev_close / ma20 - 1.0), "prev_date": expected_prev,
            "name": "", "pool_origin": "reconstructed_pit_daily",
        }
    stats["pool_n"] = len(pool)
    return pool, dict(stats)


# ═════════════════════════════ 10:00 棒构造 ═════════════════════════════

def _parse_minute_index(raw: dict) -> dict:
    """{code: {day: [(hm, o, h, l, c, v), ...]}} 已排序（runner 解析 30/5min 用）。"""
    out = {}
    for code, days in (raw or {}).items():
        cc = {}
        for day, bars in (days or {}).items():
            bb = []
            for b in sorted(bars or [], key=lambda x: x[0]):
                try:
                    bb.append((str(b[0]), float(b[1]), float(b[2]), float(b[3]),
                               float(b[4]), float(b[5]) if b[5] is not None else 0.0))
                except (TypeError, ValueError, IndexError):
                    continue
            if bb:
                cc[str(day)] = bb
        if cc:
            out[str(code)] = cc
    return out


def parse_minute_rows(rows) -> dict:
    """tushare 分钟行 [{time, open, high, low, close, volume}] → {day: [(hm,...)]}。"""
    days = defaultdict(list)
    for r in rows or []:
        try:
            t = str(r.get("time") or "")
            if len(t) < 16:
                continue
            hm = t[11:16]
            days[t[:10]].append((hm, float(r["open"]), float(r["high"]),
                                 float(r["low"]), float(r["close"]),
                                 float(r.get("volume") or 0.0)))
        except (TypeError, ValueError, KeyError):
            continue
    return {d: sorted(v, key=lambda x: x[0]) for d, v in days.items()}


def vwap_proxy_5min(bars5_day) -> tuple:
    """09:30–10:00 5 分钟棒成交量加权典型价（代理 VWAP，不是生产 amount/volume）。"""
    if not bars5_day:
        return None, "no_5min"
    sel = [b for b in bars5_day if b[0] <= "10:00"]
    if len(sel) < 4 or sel[0][0] > "09:40":
        return None, "insufficient_5min_before_1000"
    vol = sum(b[5] for b in sel if b[5] > 0)
    if not (vol > 0):
        return None, "zero_5min_volume"
    acc = sum(((b[2] + b[3] + b[4]) / 3.0) * b[5] for b in sel if b[5] > 0)
    return float(acc / vol), "vwap_proxy_5min"


def build_bar_from_30min(day_bars, prev_close: float) -> dict:
    """由 30min 缓存构造 10:00 棒（优先精确 10:00；缺则 bar_missing，不 fallback）。"""
    if not day_bars:
        return {"ok": False, "reason": "no_minute_bars"}
    by_hm = {b[0]: b for b in day_bars}
    b10 = by_hm.get("10:00")
    if b10 is None:
        return {"ok": False, "reason": "missing_exact_1000"}
    b0930 = by_hm.get("09:30")
    lows = [b10[3]] + ([b0930[3]] if b0930 else [])
    highs = [b10[2]] + ([b0930[2]] if b0930 else [])
    return {
        "ok": True, "open": float(b10[1]), "high": float(max(highs)),
        "low": float(min(lows)), "close": float(b10[4]),
        "volume": float(b10[5]) if b10[5] and b10[5] > 0 else 1.0,
        "has_0930": bool(b0930), "prev_close": float(prev_close),
    }


def make_proxy_vwap(bar: dict, bars5_day) -> tuple:
    """缺 amount 时显式构造代理 VWAP：优先 5min VWAP，否则 10:00 棒典型价。"""
    v, why = vwap_proxy_5min(bars5_day)
    if v is not None and v > 0:
        return v, why
    typical = (float(bar["high"]) + float(bar["low"]) + float(bar["close"])) / 3.0
    return float(typical), "vwap_proxy_typical_price(5min=%s)" % why


def bar_for_evaluate(bar_dict: dict, vwap: float) -> dict:
    """把研究棒编码为生产 evaluate 需要的 {low, close, amount, volume, open}。

    amount = vwap * volume（volume>0）⇒ evaluate 内的 amount/volume == vwap。
    对 exact snapshot vwap 为生产原始值；对代理 VWAP 会显式标记 data_grade=proxy_replay。
    """
    vol = float(bar_dict.get("volume") or 1.0)
    if not (vol > 0):
        vol = 1.0
    out = {"low": float(bar_dict["low"]), "close": float(bar_dict["close"]),
           "amount": float(vwap) * vol, "volume": vol}
    if bar_dict.get("open") is not None and math.isfinite(float(bar_dict["open"])) and float(bar_dict["open"]) > 0:
        out["open"] = float(bar_dict["open"])
    return out


def bar_from_decision_snapshot(rec: dict) -> dict:
    """生产 decision 快照的 pool 行 → 10:00 棒（vwap 为生产原始观测值）。"""
    try:
        pc = float(rec.get("prev_close")); low = float(rec.get("low"))
        close = float(rec.get("close")); vwap = float(rec.get("vwap"))
    except (TypeError, ValueError):
        return {"ok": False, "reason": "snapshot_fields_missing"}
    if not all(math.isfinite(x) and x > 0 for x in (pc, low, close, vwap)):
        return {"ok": False, "reason": "snapshot_fields_invalid"}
    og = rec.get("open_gap")
    opn = None
    if og is not None:
        try:
            og_f = float(og)
            if math.isfinite(og_f):
                opn = pc * (1.0 + og_f)
        except (TypeError, ValueError):
            opn = None
    return {
        "ok": True, "open": opn, "high": max(low, close), "low": low, "close": close,
        "volume": 1.0, "vwap": vwap, "vwap_source": "production_snapshot",
        "bar_source": "production_decision_snapshot",
        "open_gap_missing": opn is None,
    }


# ═════════════════════════════ 日视图（退出路径） ═════════════════════════════

class MarketView:
    """按 (code, day) 惰性构造 30min/5min/日线视图；不读写任何生产路径。"""

    def __init__(self, bundle: dict, cfg: dict):
        self.calendar = list(bundle.get("calendar") or [])
        self.daily_prep = bundle.get("_daily_prep") or prepare_daily(bundle.get("daily") or {})
        self.m30 = bundle.get("_m30_parsed")
        if self.m30 is None:
            self.m30 = _parse_minute_index(bundle.get("mins30") or {})
        self.m5 = bundle.get("_m5_parsed")
        if self.m5 is None:
            self.m5 = _parse_minute_index(bundle.get("mins5") or {})
        self.boards = bundle.get("boards") or {}
        self.meta = bundle.get("meta") or {}
        self._cache = {}
        self.cal_index = {d: i for i, d in enumerate(self.calendar)}

    def _daily_row(self, code: str, day: str):
        prep = self.daily_prep.get(code)
        if not prep:
            return None
        return prep["by_date"].get(day)

    def _prev_close_of(self, code: str, day: str):
        prep = self.daily_prep.get(code)
        if not prep:
            return None
        i = bisect.bisect_left(prep["dates"], day)
        if i <= 0:
            return None
        return float(prep["closes"][i - 1])

    def day_view(self, code: str, day: str) -> dict:
        key = (code, day)
        if key in self._cache:
            return self._cache[key]
        row = self._daily_row(code, day)
        has_daily = row is not None
        volume_zero = bool(row is not None and row[4] <= 0)
        bars30 = (self.m30.get(code) or {}).get(day) or []
        by_hm = {b[0]: b for b in bars30}
        b10 = by_hm.get("10:00")
        b0930 = by_hm.get("09:30")
        has_1000 = b10 is not None
        daily_ok = bool(row is not None and all(math.isfinite(x) for x in row[:4]) and row[4] > 0)
        traded = bool(daily_ok or bars30)
        h1000 = l1000 = c1000 = None
        if has_1000:
            highs = [b10[2]] + ([b0930[2]] if b0930 else [])
            lows = [b10[3]] + ([b0930[3]] if b0930 else [])
            h1000 = float(max(highs)); l1000 = float(min(lows)); c1000 = float(b10[4])
        b15 = by_hm.get("15:00")
        mismatch = False
        mismatch_pct = None
        if row is not None and b15 is not None and float(row[3]) > 0:
            mismatch_pct = (float(b15[4]) / float(row[3]) - 1.0) * 100.0
            mismatch = abs(mismatch_pct) > 0.5
        # 有 30min 棒时优先用 raw 棒聚合（与 10:00 入场价同口径），避免复权日线混用
        if bars30:
            o_val = float(b0930[1]) if b0930 is not None else float(bars30[0][1])
            h_val = float(max(b[2] for b in bars30))
            l_val = float(min(b[3] for b in bars30))
            c_val = float(b15[4]) if b15 is not None else float(bars30[-1][4])
        elif daily_ok:
            o_val, h_val, l_val, c_val = (float(row[0]), float(row[1]), float(row[2]), float(row[3]))
        else:
            o_val = h_val = l_val = c_val = None
        close_val = None; close_source = None
        if b15 is not None:
            close_val = float(b15[4]); close_source = "30min_15:00"
        elif daily_ok:
            close_val = float(row[3]); close_source = "daily_kline_close"
        open_val = None; open_source = None
        if b0930 is not None:
            open_val = float(b0930[1]); open_source = "30min_09:30_open"
        elif bars30:
            open_val = float(bars30[0][1]); open_source = "30min_first_open"
        elif daily_ok:
            open_val = float(row[0]); open_source = "daily_kline_open"
        # post-10:00 path for B3
        path_low = None; path_res = None; path_bars = 0
        b5day = (self.m5.get(code) or {}).get(day) or []
        post5 = [b for b in b5day if b[0] > "10:00"]
        if post5:
            path_low = float(min(b[3] for b in post5)); path_res = "5min"; path_bars = len(post5)
        else:
            post30 = [b for hm, b in [(x[0], x) for x in bars30] if hm in
                      ("10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00")]
            if post30:
                path_low = float(min(b[3] for b in post30)); path_res = "30min"; path_bars = len(post30)
        prev_close = self._prev_close_of(code, day)
        v = {
            "code": code, "day": day, "has_daily": has_daily, "traded": traded,
            "volume_zero": volume_zero, "has_1000": has_1000,
            "h1000": h1000, "l1000": l1000, "c1000": c1000,
            "close": close_val, "close_source": close_source,
            "open": open_val, "open_source": open_source,
            "o": o_val, "h": h_val, "l": l_val, "c": c_val,
            "prev_close": prev_close,
            "path_low_post1000": path_low, "path_resolution": path_res,
            "path_bars": path_bars,
            "has_5min": bool(b5day), "has_30min": bool(bars30),
            "n_30min_bars": len(bars30),
            "price_adjustment_mismatch": bool(mismatch),
            "daily_close_mismatch_pct": mismatch_pct,
        }
        self._cache[key] = v
        return v


def minute_prev_close(view, code: str, prev_date: str):
    """minute 缓存的上一交易日收盘（raw，不复权），用于校验日线复权口径。"""
    for src, tag in ((view.m30, "minute30"), (view.m5, "minute5")):
        bars = (src.get(code) or {}).get(prev_date) or []
        if not bars:
            continue
        b15 = next((b for b in reversed(bars) if b[0] == "15:00"), None)
        if b15 and b15[4] > 0:
            return float(b15[4]), tag + "_1500"
        last = bars[-1]
        if last[4] > 0:
            return float(last[4]), tag + "_last"
    return None, None


def path_resolution_of_view(view: dict) -> str:
    """真实数据最高分钟分辨率（用于数据等级；1min 只有合成数据才可能具备）。"""
    if view.get("path_resolution") == "1min":
        return "1min"
    if view.get("has_5min"):
        return "5min"
    if view.get("has_30min"):
        return "30min"
    return "none"


# ═════════════════════════════ 退出引擎（调用生产纯函数） ═════════════════════════════

def _exit_result(status, **kw):
    base = {
        "status": status, "exit_date": None, "exit_price": None,
        "exit_reason": None, "exit_leg": None, "held_days": None,
        "halt_days": 0, "missing_reason": None, "missing_date": None,
        "morning_plan_log": [], "close_plan_log": [],
        "exit_price_source": None, "sim_days": 0,
    }
    base.update(kw)
    return base


def simulate_exit(trade: dict, view: MarketView, cfg: dict) -> dict:
    """生产卖侧规则逐日重放（build_morning_sell_plan → build_sell_plan）。

    禁止当日卖（T+1）；停牌日不卖不顺延错位；缺 10:00 棒显式 missing_data；
    跌停封死不能卖；数据用尽未闭合 → open_censored。
    """
    code = str(trade["code"])
    d0 = str(trade["date"])
    entry = float(trade["entry"])
    dev20 = trade.get("dev20")
    temp = trade.get("temp")
    board = trade.get("board", "")
    name = trade.get("name", "")
    cal = view.calendar
    i0 = view.cal_index.get(d0)
    if i0 is None:
        return _exit_result(MISSING_DATA, missing_reason="entry_date_not_in_calendar")
    later = cal[i0 + 1:]
    if not later:
        return _exit_result(OPEN_CENSORED, missing_reason="no_future_calendar")
    pos = {"entry_date": d0, "entry_price": entry, "dev20": dev20,
           "days_held": 0, "temp": temp, "qty": int(cfg.get("min_lot", 100)),
           "board": board}
    halt_days = 0
    morning_log = []
    close_log = []
    saw_traded_price = False
    for h, day in enumerate(later, start=1):
        dv = view.day_view(code, day)
        if not dv["traded"]:
            halt_days += 1
            continue
        if not dv["has_1000"]:
            return _exit_result(
                MISSING_DATA, missing_reason="missing_10am_bar", missing_date=day,
                held_days=h, halt_days=halt_days,
                morning_plan_log=morning_log, close_plan_log=close_log, sim_days=h)
        if dv.get("price_adjustment_mismatch"):
            return _exit_result(
                MISSING_DATA, missing_reason="price_adjustment_mismatch", missing_date=day,
                held_days=h, halt_days=halt_days,
                morning_plan_log=morning_log, close_plan_log=close_log, sim_days=h)
        saw_traded_price = True
        # ── 10:00 早盘冲高卖（D+1 起）──
        pos["days_held"] = max(0, h - 1)          # 生产：早盘时 D+1 的 days_held==0
        mplan = call_production_morning_plan({code: pos}, {code: dv["h1000"]}, day)
        mrow = mplan[0] if mplan else {"reason": "no_plan"}
        morning_log.append({"date": day, "reason": mrow.get("reason"),
                            "pop_target": mrow.get("pop_target")})
        if mrow.get("reason") == "pop_sell":
            if not locked_limit_down_1000(dv, dv["prev_close"], code, name):
                return _exit_result(
                    RESOLVED, exit_date=day, exit_price=float(dv["c1000"]),
                    exit_reason="pop_sell", exit_leg=mrow.get("exit_leg", "pop"),
                    held_days=h, halt_days=halt_days, morning_plan_log=morning_log,
                    close_plan_log=close_log, exit_price_source="10:00_close_proxy_30min",
                    sim_days=h)
            # 跌停封死：无法成交，继续持有
        # ── 14:50 止损/到期（用生产日历天数口径）──
        _dec, executor, _pre = production_modules()
        dh = executor._days_held_by_calendar(d0, day, cal)
        pos["days_held"] = int(dh) if dh is not None else h
        close_px = dv["close"]
        if close_px is None or not (close_px > 0):
            continue
        splan = call_production_close_plan({code: pos}, {code: float(close_px)}, day)
        srow = splan[0] if splan else {"reason": "no_plan"}
        close_log.append({"date": day, "reason": srow.get("reason"),
                          "exit_leg": srow.get("exit_leg")})
        if srow.get("reason") in ("horizon_expired", "sl5_deep"):
            if locked_limit_down_close(dv, dv["prev_close"], code, name):
                continue
            return _exit_result(
                RESOLVED, exit_date=day, exit_price=float(close_px),
                exit_reason=srow.get("reason"), exit_leg=srow.get("exit_leg"),
                held_days=h, halt_days=halt_days, morning_plan_log=morning_log,
                close_plan_log=close_log,
                exit_price_source="15:00_close_proxy_for_1450(%s)" % dv["close_source"],
                sim_days=h)
    if not saw_traded_price:
        return _exit_result(MISSING_DATA, missing_reason="no_traded_price_after_entry",
                            halt_days=halt_days, morning_plan_log=morning_log,
                            close_plan_log=close_log, sim_days=len(later))
    return _exit_result(OPEN_CENSORED, halt_days=halt_days,
                        missing_reason="data_ended_before_exit" if halt_days else None,
                        morning_plan_log=morning_log, close_plan_log=close_log,
                        sim_days=len(later))


def simulate_fixed_d1_1000(trade: dict, view: MarketView, cfg: dict) -> dict:
    """B1：固定 D+1 10:00 退出（T+1 下最早可卖时点）。"""
    code = str(trade["code"]); d0 = str(trade["date"]); name = trade.get("name", "")
    cal = view.calendar
    i0 = view.cal_index.get(d0)
    if i0 is None:
        return _exit_result(MISSING_DATA, missing_reason="entry_date_not_in_calendar")
    later = cal[i0 + 1:]
    if not later:
        return _exit_result(OPEN_CENSORED, missing_reason="no_future_calendar")
    halt_days = 0
    for h, day in enumerate(later, start=1):
        dv = view.day_view(code, day)
        if not dv["traded"]:
            halt_days += 1
            continue
        if not dv["has_1000"]:
            return _exit_result(MISSING_DATA, missing_reason="missing_10am_bar",
                                missing_date=day, held_days=h, halt_days=halt_days, sim_days=h)
        if dv.get("price_adjustment_mismatch"):
            return _exit_result(MISSING_DATA, missing_reason="price_adjustment_mismatch",
                                missing_date=day, held_days=h, halt_days=halt_days, sim_days=h)
        if locked_limit_down_1000(dv, dv["prev_close"], code, name):
            continue
        return _exit_result(RESOLVED, exit_date=day, exit_price=float(dv["c1000"]),
                            exit_reason="fixed_d1_1000", exit_leg="B1_fixed_exit",
                            held_days=h, halt_days=halt_days, sim_days=h,
                            exit_price_source="10:00_close_proxy_30min")
    return _exit_result(OPEN_CENSORED, halt_days=halt_days,
                        missing_reason="data_ended_before_exit", sim_days=len(later))


# ═════════════════════════════ 选股（先冻结，不看未来） ═════════════════════════════

def freeze_digest(date: str, picks: list) -> str:
    payload = {
        "date": str(date),
        "picks": [[str(p["code"]), round(float(p["gap"]), 12)] for p in picks],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def selection_log_row(date, code, cand, bar_info, status, reason, **extra):
    row = {
        "date": date, "code": str(code), "name": cand.get("name", ""),
        "board": cand.get("board", ""), "prev_date": cand.get("prev_date", ""),
        "prev_close": cand.get("prev_close"), "ma20": cand.get("ma20"),
        "dev20": cand.get("dev20"),
        "open": bar_info.get("open") if bar_info else None,
        "high": bar_info.get("high") if bar_info else None,
        "low": bar_info.get("low") if bar_info else None,
        "close": bar_info.get("close") if bar_info else None,
        "vwap": bar_info.get("vwap") if bar_info else None,
        "vwap_source": bar_info.get("vwap_source", "missing") if bar_info else "missing",
        "bar_source": bar_info.get("bar_source", "missing") if bar_info else "missing",
        "bar_ok": bool(bar_info.get("ok")) if bar_info else False,
        "bar_missing_reason": ((bar_info.get("reason") or "") if (bar_info and not bar_info.get("ok")) else ""),
        "data_grade": bar_info.get("data_grade", "proxy_replay") if bar_info else "proxy_replay",
        "production_ready": bool(bar_info.get("production_ready", False)) if bar_info else False,
        "degrade_reasons": ("|".join(bar_info.get("degrade_reasons") or [])
                            if (bar_info and bar_info.get("ok")) else
                            ("bar_missing:" + str((bar_info or {}).get("reason") or "unknown"))),
        "gap10": None, "open_gap": None,
        "status": status, "reason": reason, "selection_rank": None,
        "pool_n": extra.get("pool_n"), "n_tradable": extra.get("n_tradable"),
        "freeze_digest": extra.get("freeze_digest", ""),
        "snapshot_available": extra.get("snapshot_available", False),
        "snapshot_status": extra.get("snapshot_status", ""),
        "snapshot_reason": extra.get("snapshot_reason", ""),
        "pool_origin": cand.get("pool_origin", ""),
        "pool_source": extra.get("pool_source", ""),
        "price_pit_pass": extra.get("price_pit_pass", True),
        "universe_pit_pass": extra.get("universe_pit_pass"),
        "universe_source_path": extra.get("universe_source_path", ""),
        "universe_source_sha256": extra.get("universe_source_sha256", ""),
        "universe_visible_time": extra.get("universe_visible_time", ""),
        "universe_na_reason": extra.get("universe_na_reason", ""),
        "watchlist_source_path": extra.get("watchlist_source_path", ""),
        "watchlist_sha256": extra.get("watchlist_sha256", ""),
        "watchlist_visible_time": extra.get("watchlist_visible_time", ""),
        "watchlist_na_reason": extra.get("watchlist_na_reason", ""),
        "board_map_source_path": extra.get("board_map_source_path", ""),
        "board_map_sha256": extra.get("board_map_sha256", ""),
        "board_map_visible_time": extra.get("board_map_visible_time", ""),
        "board_map_na_reason": extra.get("board_map_na_reason", ""),
    }
    if bar_info and bar_info.get("ok"):
        try:
            pc = float(cand["prev_close"])
            row["gap10"] = float(bar_info["close"]) / pc - 1.0
            if bar_info.get("open") is not None and math.isfinite(float(bar_info["open"])) and pc > 0:
                row["open_gap"] = float(bar_info["open"]) / pc - 1.0
        except (TypeError, ValueError, KeyError, ZeroDivisionError):
            pass
    return row


def universe_provenance_for(bundle: dict, date: str) -> dict:
    """FIX1/F6.2：为每日选股显式提供 pool_source 与 universe/watchlist/board map 血缘。

    price_pit_pass=True 只表示价格切面 as-of；不等于 universe_pit_pass。
    无历史 as-of 宇宙快照时 visible_time 填 NA 原因，不伪造历史可见时间。
    """
    um = bundle.get("universe_meta") or {}
    snap_meta = (bundle.get("snapshot_meta") or {}).get(date) or {}
    watch = um.get("watchlist") or {}
    boardm = um.get("board_map") or {}
    is_snap = bool((bundle.get("snapshots") or {}).get(date))
    if is_snap:
        pool_source = "production_snapshot"
        universe_pit_pass = True
        usrc = snap_meta.get("source_file") or "production_decision_snapshot_file"
        usha = snap_meta.get("source_sha256") or ""
        uvt = snap_meta.get("generated_at") or "NA:snapshot_generated_at_missing"
        una = ""
    else:
        pool_source = "current_universe_reconstructed"
        universe_pit_pass = False
        usrc = um.get("universe_source_path") or "NA:current_full_market_meta"
        usha = um.get("universe_sha256") or ""
        uvt = "NA"
        una = "no_historical_as_of_universe_snapshot_current_meta_applied_retroactively"
    return {
        "pool_source": pool_source,
        "price_pit_pass": True,
        "universe_pit_pass": universe_pit_pass,
        "universe_source_path": usrc,
        "universe_source_sha256": usha,
        "universe_visible_time": uvt,
        "universe_na_reason": una,
        "watchlist_source_path": watch.get("path") or um.get("watchlist_source_path") or "NA:current_watchlist",
        "watchlist_sha256": watch.get("sha256") or um.get("watchlist_sha256") or "",
        "watchlist_visible_time": "NA",
        "watchlist_na_reason": "no_historical_as_of_watchlist_snapshot",
        "board_map_source_path": boardm.get("path") or um.get("board_map_source_path") or "NA:current_board_map",
        "board_map_sha256": boardm.get("sha256") or um.get("board_map_sha256") or "",
        "board_map_visible_time": "NA",
        "board_map_na_reason": "no_historical_as_of_board_map_snapshot",
    }


def select_dates(bundle: dict, cfg: dict, view: MarketView) -> dict:
    """Phase A：逐日 as-of 选股 + top4 冻结（只读 10:00 及以前信息）。"""
    calendar = list(bundle.get("calendar") or [])
    daily_prep = view.daily_prep
    boards = bundle.get("boards") or {}
    meta = bundle.get("meta") or {}
    sent_ma = bundle.get("sent_ma") or {}
    snapshots = bundle.get("snapshots") or {}
    snapshot_meta = bundle.get("snapshot_meta") or {}
    start = str(cfg.get("start_date", "0000-01-01"))
    end = str(cfg.get("end_date", "9999-12-31"))
    top_n = int(cfg.get("top_n", 4))
    gap_cap = cfg.get("gap_cap", 0.08)
    board_top_n = int(cfg.get("board_top_n", 5))
    lu_threshold = float(cfg.get("lu_threshold", 0.095))
    dates = [d for d in calendar if start <= d <= end]
    logs = []
    picks_by_date = {}
    date_stats = {}
    day_audit = {}
    for date in dates:
        prev_date = prev_trading_day(calendar, date)
        snap_pool = snapshots.get(date)
        snap_meta = snapshot_meta.get(date) or {}
        recon_pool, pool_stats = build_pit_pool(
            date, calendar, daily_prep, boards,
            board_top_n=board_top_n, lu_threshold=lu_threshold)
        if snap_pool:
            pool = {}
            for code, rec in snap_pool.items():
                code = str(code)
                board = rec.get("board") or boards.get(code, "")
                name = rec.get("name") or (meta.get(code) or {}).get("name", "")
                try:
                    pc = float(rec.get("prev_close")); ma20 = float(rec.get("ma20"))
                except (TypeError, ValueError):
                    pc = ma20 = None
                if pc is not None and ma20 is not None and math.isfinite(pc) and pc > 0 \
                        and math.isfinite(ma20) and ma20 > 0:
                    pool[code] = {
                        "prev_close": pc, "ma20": ma20, "board": board,
                        "dev20": float(pc / ma20 - 1.0), "prev_date": prev_date,
                        "name": name, "pool_origin": "production_snapshot",
                        "snapshot_status": rec.get("status", ""),
                        "snapshot_reason": rec.get("reason", ""),
                    }
            # 归档 picks 行在生产快照里缺 bar 字段（low/close/vwap/prev_close/ma20）；
            # 仍以归档 picks 为权威入选（生产 10:00 决策留痕），入场价取 30min 10:00 棒。
            archived_picks = sorted(
                [p for p in (snap_meta.get("picks_full") or []) if isinstance(p, dict)],
                key=lambda p: (int(p.get("rank") or 99), str(p.get("code"))))
            for p in archived_picks:
                code = str(p.get("code") or "").zfill(6)
                if not code.isdigit():
                    continue
                pit_sl = pit_daily_slice(daily_prep.get(code), date, calendar)
                dv0 = view.day_view(code, date)
                if dv0["traded"] and dv0["has_1000"]:
                    entry_px = float(dv0["c1000"])
                else:
                    entry_px = None
                snap_gap = p.get("gap")
                try:
                    snap_gap_f = float(snap_gap)
                except (TypeError, ValueError):
                    snap_gap_f = None
                if entry_px is not None and snap_gap_f is not None and snap_gap_f > -1:
                    # raw 昨收 = raw 入场价 / (1+生产快照 gap)，避免复权日线与分钟 raw 价错位
                    pc = entry_px / (1.0 + snap_gap_f)
                    pc_src = "derived_from_snapshot_gap_and_raw_entry"
                    if pit_sl.get("ok"):
                        ma20 = float(pit_sl["ma20"]); dev20 = float(pit_sl["dev20"])
                    else:
                        ma20 = None; dev20 = None
                elif pit_sl.get("ok"):
                    pc = float(pit_sl["prev_close"]); ma20 = float(pit_sl["ma20"])
                    dev20 = float(pit_sl["dev20"]); pc_src = "pit_daily_asof_prev_close"
                else:
                    continue
                if code not in pool:
                    pool[code] = {
                        "prev_close": pc, "ma20": ma20, "board": p.get("board") or boards.get(code, ""),
                        "dev20": dev20, "prev_date": prev_date,
                        "name": p.get("name") or (meta.get(code) or {}).get("name", ""),
                        "pool_origin": "production_decision_snapshot_pick",
                        "snapshot_status": "picked", "snapshot_reason": "ok",
                    }
                else:
                    pool[code].update({
                        "pool_origin": "production_decision_snapshot_pick",
                        "snapshot_status": "picked", "snapshot_reason": "ok",
                        "prev_close": pc if pc_src.startswith("derived_") else
                        (pool[code].get("prev_close") or pc),
                        "ma20": pool[code].get("ma20") or ma20,
                        "dev20": (pool[code].get("dev20") if pool[code].get("dev20") is not None
                                  else dev20),
                    })
                pool[code]["snapshot_gap"] = snap_gap_f
                pool[code]["prev_close_source"] = pc_src
            pool_source = "production_snapshot"
        else:
            pool = recon_pool
            for code, v in pool.items():
                v["name"] = (meta.get(code) or {}).get("name", v.get("name", ""))
            pool_source = "current_universe_reconstructed"

        bars_eval = {}
        bar_infos = {}
        for code, cand in pool.items():
            bi = None
            if snap_pool and code in snap_pool:
                bi = bar_from_decision_snapshot(snap_pool[code])
                if bi.get("ok"):
                    bi["ok"] = True
                    vwap = bi["vwap"]
                else:
                    # 快照 picked 行缺 bar 字段 → 显式降级到 30min 10:00 棒 + VWAP 代理
                    dv = view.day_view(code, date)
                    if dv["traded"] and dv["has_1000"]:
                        b = {"open": dv["open"] if dv["open"] is not None else None,
                             "high": dv["h1000"], "low": dv["l1000"], "close": dv["c1000"],
                             "volume": 1.0}
                        b30 = (view.m30.get(code) or {}).get(date) or []
                        b10 = next((x for x in b30 if x[0] == "10:00"), None)
                        if b10 and b10[5] > 0:
                            b["volume"] = float(b10[5])
                        b5 = (view.m5.get(code) or {}).get(date) or []
                        vwap, vwhy = make_proxy_vwap(b, b5)
                        bi = {**b, "vwap": vwap, "vwap_source": vwhy,
                              "bar_source": "production_snapshot_pick+tushare_30min_10am"}
                        bi["ok"] = True
                    else:
                        bi = {"ok": False, "reason": "snapshot_fields_missing_or_no_30min_bar"}
            else:
                dv = view.day_view(code, date)
                if dv["traded"] and dv["has_1000"]:
                    raw_prev, raw_src = minute_prev_close(view, code, prev_date)
                    if raw_prev is None:
                        bi = {"ok": False, "reason": "prev_close_unverified_no_prev_minute"}
                    elif abs(raw_prev / float(cand["prev_close"]) - 1.0) > 0.005:
                        bi = {"ok": False,
                              "reason": "corporate_action_or_adjustment_mismatch",
                              "raw_prev_close": raw_prev,
                              "daily_prev_close": float(cand["prev_close"])}
                    else:
                        cand["prev_close"] = float(raw_prev)
                        cand["prev_close_source"] = raw_src
                        b = {"open": dv["open"] if dv["open"] is not None else
                             ((view.m30.get(code) or {}).get(date) or [[None, None]])[0][1],
                             "high": dv["h1000"], "low": dv["l1000"], "close": dv["c1000"],
                             "volume": 1.0}
                        # 用 30min 10:00 棒的真实 volume 编码 amount/volume=VWAP
                        b30 = (view.m30.get(code) or {}).get(date) or []
                        b10 = next((x for x in b30 if x[0] == "10:00"), None)
                        if b10 and b10[5] > 0:
                            b["volume"] = float(b10[5])
                        b5 = (view.m5.get(code) or {}).get(date) or []
                        vwap, vwhy = make_proxy_vwap(b, b5)
                        bi = {**b, "vwap": vwap, "vwap_source": vwhy,
                              "bar_source": "tushare_30min_10am"}
                        bi["ok"] = True
                else:
                    bi = {"ok": False,
                          "reason": ("bar_missing_no_1000" if dv["traded"] else
                                     ("halted_no_daily" if not dv["has_daily"] else "no_minute_bars"))}
            if bi and bi.get("ok"):
                grade = grade_execution_data(bi.get("vwap_source", "missing"),
                                             path_resolution_of_view(view.day_view(code, date)),
                                             "30min_close_proxy")
                # 对合成 1min 路径：允许 bundle 显式声明
                if (bundle.get("synthetic_path_resolution") or "") == "1min":
                    grade = grade_execution_data(bi.get("vwap_source", "missing"),
                                                 "1min", "1min")
                bi["data_grade"] = grade["data_grade"]
                bi["production_ready"] = grade["production_ready"]
                bi["degrade_reasons"] = list(grade["degrade_reasons"])
                if bi.get("open_gap_missing"):
                    bi["degrade_reasons"].append("open_field_missing_uses_gap_fallback")
                bars_eval[code] = bar_for_evaluate(bi, bi["vwap"])
            bar_infos[code] = bi

        prev_close = {c: v["prev_close"] for c, v in pool.items()}
        ma20 = {c: v["ma20"] for c, v in pool.items()}
        board_map = {c: v["board"] for c, v in pool.items()}
        if pool:
            result = call_production_evaluate(
                prev_close, ma20, bars_eval, board=board_map,
                top_n=top_n, gap_cap=gap_cap)
        else:
            result = {"pool_n": 0, "signals": [], "picks": [], "n_tradable": 0,
                      "rejected_board": 0, "rejected_gap": 0,
                      "diag": {"failures": [], "gates": {}, "reasons": {}}}
        eval_picks = list(result.get("picks") or [])
        snap_avail = bool(snap_pool)
        if snap_avail:
            # 归档 picks 权威（含缺 bar 字段的 picked 行）；冻结不看未来
            picks = []
            for p in sorted([x for x in (snap_meta.get("picks_full") or []) if isinstance(x, dict)],
                            key=lambda x: (int(x.get("rank") or 99), str(x.get("code")))):
                code = str(p.get("code") or "").zfill(6)
                if code not in pool:
                    continue
                cand = pool[code]
                bi = bar_infos.get(code)
                gap_v = None
                if bi and bi.get("ok"):
                    try:
                        gap_v = float(bi["close"]) / float(cand["prev_close"]) - 1.0
                    except (TypeError, ValueError, ZeroDivisionError):
                        gap_v = None
                if gap_v is None:
                    try:
                        gap_v = float(p.get("gap"))
                    except (TypeError, ValueError):
                        gap_v = 0.0
                picks.append({"code": code, "gap": float(gap_v),
                              "board": cand.get("board", ""), "decision": "trade",
                              "reason": "production_snapshot_picked"})
        else:
            picks = eval_picks
        digest = freeze_digest(date, picks)
        pick_rank = {str(p["code"]): i + 1 for i, p in enumerate(picks)}
        fail_map = {str(f.get("code")): f for f in result["diag"].get("failures") or []}
        sig_map = {str(s.get("code")): s for s in result.get("signals") or []}
        pool_n = int(result.get("pool_n") or 0)
        n_tradable = int(result.get("n_tradable") or 0)
        # 生产 decision 模块 MIN_POOL
        dec, _exec, _pre = production_modules()
        min_pool = int(getattr(dec, "MIN_POOL", 0))
        pool_lt_min = pool_n < min_pool

        # 快照复现审计（仅当有生产快照）
        repro = {}
        if snap_avail:
            expected_picks = [str(c).zfill(6) for c in (snap_meta.get("picks") or [])]
            got_picks = [str(p["code"]) for p in picks]
            repro["expected_picks"] = expected_picks
            repro["got_picks"] = got_picks
            repro["picks_match"] = expected_picks == got_picks
            repro["eval_picks_match_archive"] = (
                [str(p["code"]) for p in eval_picks] == expected_picks)
            status_match = 0
            status_total = 0
            mism = []
            for code, cand in pool.items():
                if cand.get("pool_origin") == "production_decision_snapshot_pick":
                    continue  # picked 行无 bar 字段，无法用 evaluate 精确复现（D6 血缘缺口）
                exp = cand.get("snapshot_status") or ""
                if exp != "failed":
                    continue
                status_total += 1
                fr = fail_map.get(code)
                got_reason = fr.get("reason") if fr else None
                if got_reason == cand.get("snapshot_reason"):
                    status_match += 1
                elif len(mism) < 10:
                    mism.append({"code": code,
                                 "snapshot_reason": cand.get("snapshot_reason"),
                                 "reeval_reason": got_reason,
                                 "snapshot_gates": None})
            repro["status_match_n"] = status_match
            repro["status_total"] = status_total
            repro["mismatches_sample"] = mism
            picked_codes = [str(x).zfill(6) for x in
                            (snap_meta.get("picks") or [])]
            repro["picked_total"] = len(picked_codes)
            repro["picked_with_entry_bar"] = sum(
                1 for c in picked_codes if (bar_infos.get(c) or {}).get("ok"))
            repro["picked_missing_entry_bar"] = sum(
                1 for c in picked_codes if not (bar_infos.get(c) or {}).get("ok"))
            repro["picked_rows_with_exact_snapshot_fields"] = sum(
                1 for c in picked_codes
                if c in snap_pool and all(snap_pool[c].get(k) is not None
                                          for k in ("low", "close", "vwap")))

        univ = universe_provenance_for(bundle, date)
        for code, cand in pool.items():
            bi = bar_infos.get(code)
            extra = {"pool_n": pool_n, "n_tradable": n_tradable, "freeze_digest": digest,
                     "snapshot_available": snap_avail,
                     "snapshot_status": cand.get("snapshot_status", ""),
                     "snapshot_reason": cand.get("snapshot_reason", ""),
                     **univ}
            if code in pick_rank:
                logs.append(selection_log_row(date, code, cand, bi, SELECTED, "ok",
                                              selection_rank=pick_rank[code], **extra))
                if cand.get("snapshot_gap") is not None:
                    logs[-1]["snapshot_gap"] = cand.get("snapshot_gap")
                    logs[-1]["prev_close_source"] = cand.get("prev_close_source", "")
            elif code in fail_map:
                why = fail_map[code].get("reason") or "failed"
                if bi is not None and not bi.get("ok") and bi.get("reason") \
                        and bi.get("reason") != "bar_missing":
                    why = str(bi.get("reason"))
                logs.append(selection_log_row(date, code, cand, bi, REJECTED, why, **extra))
            elif code in sig_map:
                s = sig_map[code]
                if s.get("decision") == "trade":
                    why = "min_pool_fail" if pool_lt_min else "below_top_n"
                else:
                    why = s.get("reason") or "not_tradable"
                logs.append(selection_log_row(date, code, cand, bi, REJECTED, why, **extra))
            elif bi is None or not bi.get("ok"):
                why = (bi or {}).get("reason") or "bar_missing"
                logs.append(selection_log_row(date, code, cand, bi, REJECTED, why, **extra))
            else:
                logs.append(selection_log_row(date, code, cand, bi, REJECTED,
                                              "not_in_evaluation", **extra))

        picks_by_date[date] = {
            "date": date, "picks": picks, "digest": digest,
            "prev_date": prev_date, "pool_source": pool_source,
            "pool_n": pool_n, "n_tradable": n_tradable,
            "snapshot_available": snap_avail,
            "snapshot_repro": repro,
            "pool_snapshot_n": len(snap_pool) if snap_pool else 0,
        }
        # 数据质量行
        bar_ok = [c for c, b in bar_infos.items() if b and b.get("ok")]
        bmr = Counter(str((bar_infos.get(c) or {}).get("reason") or "unknown")
                      for c in pool if not (bar_infos.get(c) or {}).get("ok"))
        vwap_src = Counter((bar_infos[c].get("vwap_source") or "missing") for c in pool)
        date_stats[date] = {
            "date": date, "calendar_prev": prev_date,
            "pool_source": pool_source,
            "price_pit_pass": True,
            "universe_pit_pass": univ["universe_pit_pass"],
            "universe_source_path": univ["universe_source_path"],
            "universe_source_sha256": univ["universe_source_sha256"],
            "universe_visible_time": univ["universe_visible_time"],
            "universe_na_reason": univ["universe_na_reason"],
            "watchlist_source_path": univ["watchlist_source_path"],
            "watchlist_sha256": univ["watchlist_sha256"],
            "watchlist_visible_time": univ["watchlist_visible_time"],
            "board_map_source_path": univ["board_map_source_path"],
            "board_map_sha256": univ["board_map_sha256"],
            "board_map_visible_time": univ["board_map_visible_time"],
            "snapshot_available": snap_avail,
            "snapshot_pool_n": len(snap_pool) if snap_pool else 0,
            "reconstructed_pool_n": len(recon_pool),
            "snapshot_vs_reconstructed_overlap": (
                len(set(snap_pool) & set(recon_pool)) if snap_pool else None),
            "reconstructed_stale_dropped": pool_stats.get("stale_prev_close"),
            "reconstructed_fresh": pool_stats.get("fresh"),
            "hot_boards_reconstructed": pool_stats.get("hot_boards", ""),
            "pool_n": pool_n,
            "pool_with_bar": len(bar_ok),
            "pool_missing_bar": len(pool) - len(bar_ok),
            "bar_missing_reason_counts": json.dumps(dict(bmr), ensure_ascii=False),
            "vwap_snapshot_exact_n": vwap_src.get("production_snapshot", 0),
            "vwap_proxy_5min_n": vwap_src.get("vwap_proxy_5min", 0),
            "vwap_proxy_typical_n": sum(v for k, v in vwap_src.items()
                                        if str(k).startswith("vwap_proxy_typical")),
            "vwap_missing_n": vwap_src.get("missing", 0),
            "min30_pool_covered_n": sum(
                1 for c in pool if (view.m30.get(c) or {}).get(date)),
            "min5_pool_covered_n": sum(
                1 for c in pool if (view.m5.get(c) or {}).get(date)),
            "selected_n": len(picks),
            "freeze_digest": digest,
            "snapshot_picks_match": repro.get("picks_match"),
            "snapshot_eval_picks_match_archive": repro.get("eval_picks_match_archive"),
            "snapshot_failed_reproduced_n": repro.get("status_match_n"),
            "snapshot_failed_total": repro.get("status_total"),
            "snapshot_picked_total": repro.get("picked_total"),
            "snapshot_picked_with_entry_bar": repro.get("picked_with_entry_bar"),
            "snapshot_picked_missing_entry_bar": repro.get("picked_missing_entry_bar"),
            "snapshot_picked_rows_with_exact_snapshot_fields": repro.get(
                "picked_rows_with_exact_snapshot_fields"),
        }
    return {"logs": logs, "picks_by_date": picks_by_date, "date_stats": date_stats}


# ═════════════════════════════ 交易样本（Phase B） ═════════════════════════════

def build_trades(bundle: dict, cfg: dict, view: MarketView, selection: dict) -> list:
    """Phase B：只对已冻结的 picks 读取未来路径并计算退出。"""
    sent_ma = bundle.get("sent_ma") or {}
    meta = bundle.get("meta") or {}
    logs = selection["logs"]
    log_by_date = defaultdict(dict)
    for r in logs:
        log_by_date[r["date"]][r["code"]] = r
    trades = []
    for date in sorted(selection["picks_by_date"]):
        day_info = selection["picks_by_date"][date]
        prev_date = day_info["prev_date"]
        temp = sent_ma.get(prev_date)
        temp = float(temp) if temp is not None and math.isfinite(float(temp)) else None
        rank = 1
        for p in day_info["picks"]:
            code = str(p["code"])
            lr = log_by_date.get(date, {}).get(code) or {}
            try:
                entry = float(lr.get("close"))
                prev_close = float(lr.get("prev_close"))
            except (TypeError, ValueError):
                base_missing = {
                    "date": date, "code": code, "name": lr.get("name", ""),
                    "board": lr.get("board", ""), "rank": rank,
                    "prev_date": prev_date, "prev_close": lr.get("prev_close"),
                    "ma20": lr.get("ma20"), "dev20": lr.get("dev20"),
                    "entry": None, "vwap": lr.get("vwap"),
                    "vwap_source": lr.get("vwap_source", "missing"),
                    "bar_source": lr.get("bar_source", "missing"),
                    "gap10": lr.get("gap10"), "open_gap": lr.get("open_gap"),
                    "data_grade": "proxy_replay", "production_ready": False,
                    "degrade_reasons": "entry_bar_missing",
                    "temp": temp, "temp_source": "missing_fail_open_mid",
                    "freeze_digest": day_info["digest"], "selection_rank": rank,
                    "pool_source": day_info.get("pool_source", ""),
                    "price_pit_pass": lr.get("price_pit_pass", True),
                    "universe_pit_pass": lr.get("universe_pit_pass"),
                    "universe_source_path": lr.get("universe_source_path", ""),
                    "universe_source_sha256": lr.get("universe_source_sha256", ""),
                    "universe_visible_time": lr.get("universe_visible_time", ""),
                    "universe_na_reason": lr.get("universe_na_reason", ""),
                    "watchlist_source_path": lr.get("watchlist_source_path", ""),
                    "watchlist_sha256": lr.get("watchlist_sha256", ""),
                    "watchlist_visible_time": lr.get("watchlist_visible_time", ""),
                    "watchlist_na_reason": lr.get("watchlist_na_reason", ""),
                    "board_map_source_path": lr.get("board_map_source_path", ""),
                    "board_map_sha256": lr.get("board_map_sha256", ""),
                    "board_map_visible_time": lr.get("board_map_visible_time", ""),
                    "board_map_na_reason": lr.get("board_map_na_reason", ""),
                    "exit_date": None, "exit_price": None, "exit_reason": None,
                    "exit_leg": None, "held_days": None, "halt_days": 0,
                    "missing_reason": "snapshot_pick_entry_bar_missing",
                    "missing_date": date, "gross_ret_pct": None, "ret_net_pct": None,
                    "status": MISSING_DATA,
                }
                trades.append(base_missing)
                rank += 1
                continue
            try:
                dev20 = float(lr.get("dev20"))
            except (TypeError, ValueError):
                dev20 = None
            bar_src = lr.get("bar_source", "")
            vwap_src = lr.get("vwap_source", "missing")
            name = lr.get("name") or (meta.get(code) or {}).get("name", "")
            bar_for_limit = {"low": lr.get("low"), "high": lr.get("high"), "close": lr.get("close")}
            grade = grade_execution_data(
                vwap_src,
                "1min" if (bundle.get("synthetic_path_resolution") or "") == "1min"
                else path_resolution_of_view(view.day_view(code, date)),
                "1min" if (bundle.get("synthetic_path_resolution") or "") == "1min"
                else "30min_close_proxy")
            base = {
                "date": date, "code": code, "name": name, "board": lr.get("board", ""),
                "rank": rank, "prev_date": prev_date, "prev_close": prev_close,
                "ma20": lr.get("ma20"), "dev20": dev20,
                "open": lr.get("open"), "high": lr.get("high"), "low": lr.get("low"),
                "entry": entry, "vwap": lr.get("vwap"), "vwap_source": vwap_src,
                "bar_source": bar_src, "gap10": lr.get("gap10"),
                "open_gap": lr.get("open_gap"),
                "data_grade": grade["data_grade"],
                "production_ready": grade["production_ready"],
                "degrade_reasons": "|".join(grade["degrade_reasons"]),
                "temp": temp, "temp_source": ("sent_ma@prev_date" if temp is not None
                                               else "missing_fail_open_mid"),
                "freeze_digest": day_info["digest"],
                "selection_rank": rank,
                "pool_source": day_info.get("pool_source", ""),
                "price_pit_pass": lr.get("price_pit_pass", True),
                "universe_pit_pass": lr.get("universe_pit_pass"),
                "universe_source_path": lr.get("universe_source_path", ""),
                "universe_source_sha256": lr.get("universe_source_sha256", ""),
                "universe_visible_time": lr.get("universe_visible_time", ""),
                "universe_na_reason": lr.get("universe_na_reason", ""),
                "watchlist_source_path": lr.get("watchlist_source_path", ""),
                "watchlist_sha256": lr.get("watchlist_sha256", ""),
                "watchlist_visible_time": lr.get("watchlist_visible_time", ""),
                "watchlist_na_reason": lr.get("watchlist_na_reason", ""),
                "board_map_source_path": lr.get("board_map_source_path", ""),
                "board_map_sha256": lr.get("board_map_sha256", ""),
                "board_map_visible_time": lr.get("board_map_visible_time", ""),
                "board_map_na_reason": lr.get("board_map_na_reason", ""),
                "exit_date": None, "exit_price": None, "exit_reason": None,
                "exit_leg": None, "held_days": None, "halt_days": 0,
                "missing_reason": None, "missing_date": None,
                "gross_ret_pct": None, "ret_net_pct": None,
                "fee_buy_pct": None, "fee_sell_pct": None,
                "morning_plan_reasons": "", "close_plan_reasons": "",
            }
            rank += 1
            if locked_limit_up(bar_for_limit, prev_close, code, name):
                base.update({"status": NO_FILL, "missing_reason": "entry_no_fill_limit_up",
                             "exit_reason": "no_fill_limit_up_locked",
                             "held_days": 0})
                trades.append(base)
                continue
            sim = simulate_exit(base, view, cfg)
            base.update({
                "status": sim["status"], "exit_date": sim["exit_date"],
                "exit_price": sim["exit_price"], "exit_reason": sim["exit_reason"],
                "exit_leg": sim["exit_leg"], "held_days": sim["held_days"],
                "halt_days": sim["halt_days"], "missing_reason": sim["missing_reason"],
                "missing_date": sim["missing_date"],
                "morning_plan_reasons": "|".join(
                    "%s:%s" % (x["date"], x["reason"]) for x in sim["morning_plan_log"]),
                "close_plan_reasons": "|".join(
                    "%s:%s" % (x["date"], x["reason"]) for x in sim["close_plan_log"]),
            })
            if sim["status"] == RESOLVED:
                ex = float(sim["exit_price"])
                base["gross_ret_pct"] = (ex / entry - 1.0) * 100.0
                base["ret_net_pct"] = net_return_pct(entry, ex, "stock")
                fr = fee_rates("stock")
                base["fee_buy_pct"] = fr["fee_buy_pct"]
                base["fee_sell_pct"] = fr["fee_sell_pct"]
            trades.append(base)
    return trades


# ═════════════════════════════ 统计（P0.7） ═════════════════════════════

def bootstrap_ci(values_by_date: dict, mode: str, iters: int, seed: int,
                 block: int = 5) -> list | None:
    """按日期聚簇/循环块 bootstrap。三个 mode 对应三个不同 estimand，不得混用。"""
    dates = [d for d in sorted(values_by_date) if values_by_date.get(d)]
    n = len(dates)
    if n == 0:
        return None
    rng = random.Random(int(seed))
    daily = [statistics.mean(values_by_date[d]) for d in dates]
    samples = []
    if mode == "trade_cluster":
        for _ in range(iters):
            picked = rng.choices(range(n), k=n)
            allv = [v for i in picked for v in values_by_date[dates[i]]]
            samples.append(statistics.mean(allv))
    elif mode == "daily_cluster":
        for _ in range(iters):
            picked = rng.choices(range(n), k=n)
            samples.append(statistics.mean(daily[i] for i in picked))
    elif mode == "circular_block":
        b = max(1, int(block))
        for _ in range(iters):
            vals = []
            while len(vals) < n:
                s = rng.randrange(n)
                vals.extend(daily[(s + k) % n] for k in range(b))
            samples.append(statistics.mean(vals[:n]))
    else:
        raise ValueError("unknown bootstrap mode: %s" % mode)
    samples.sort()
    lo = samples[int(iters * 0.025)]
    hi = samples[min(iters - 1, int(iters * 0.975))]
    return [float(lo), float(hi)]


def _by_date(rows, key):
    by = defaultdict(list)
    for r in rows:
        v = r.get(key)
        if v is None or not math.isfinite(float(v)):
            continue
        by[r["date"]].append(float(v))
    return dict(by)


def estimand_block(rows, cfg: dict, key: str = "ret_net_pct",
                   sample_label: str = "resolved_only") -> dict:
    """对同一组已闭合样本同时给出逐笔加权/日等权/时间块三个 estimand 及匹配 CI。"""
    vals = [float(r[key]) for r in rows
            if r.get(key) is not None and math.isfinite(float(r[key]))]
    if not vals:
        return {"n": 0, "n_dates": 0, "estimand": "none"}
    by_date = _by_date(rows, key)
    dates = sorted(by_date)
    daily_means = [statistics.mean(by_date[d]) for d in dates]
    iters = int(cfg.get("bootstrap_iters", 4000))
    seed = int(cfg.get("seed", 20261226))
    block = int(cfg.get("block_days", 5))
    trade_ci = bootstrap_ci(by_date, "trade_cluster", iters, seed)
    daily_ci = bootstrap_ci(by_date, "daily_cluster", iters, seed)
    block_ci = bootstrap_ci(by_date, "circular_block", iters, seed, block=block)
    cost_label = "core.cost_model stock bus/sell proportional fees (round trip %.3f bp)" % fee_rates()["round_trip_bp"]
    return {
        "trade_weighted": {
            "estimand": "mean_net_return_per_resolved_trade",
            "weights": "one_per_trade(trade_weighted)",
            "n": len(vals), "n_dates": len(dates),
            "mean_pct": float(statistics.mean(vals)),
            "median_pct": float(statistics.median(vals)),
            "win_rate_pct": float(sum(1 for v in vals if v > 0) / len(vals) * 100.0),
            "std_pct": float(statistics.stdev(vals)) if len(vals) > 1 else 0.0,
            "min_pct": float(min(vals)), "max_pct": float(max(vals)),
            "ci95": trade_ci,
            "ci_method": "date_cluster_bootstrap_pooled_trades",
            "iterations": iters, "seed": seed,
            "cost_basis": cost_label, "extra_roundtrip_bp": 0.0,
            "sample": sample_label,
        },
        "daily_equal_weight": {
            "estimand": "mean_of_daily_equal_weight_portfolio_returns",
            "weights": "equal_weight_within_entry_date_then_equal_across_dates",
            "n": len(vals), "n_dates": len(dates),
            "mean_pct": float(statistics.mean(daily_means)),
            "median_pct": float(statistics.median(daily_means)),
            "win_rate_pct": float(sum(1 for v in daily_means if v > 0) / len(daily_means) * 100.0),
            "std_pct": float(statistics.stdev(daily_means)) if len(daily_means) > 1 else 0.0,
            "ci95": daily_ci,
            "ci_method": "date_cluster_bootstrap_daily_means",
            "iterations": iters, "seed": seed,
            "cost_basis": cost_label, "extra_roundtrip_bp": 0.0,
            "sample": sample_label,
        },
        "time_block_sensitivity": {
            "estimand": "mean_of_daily_equal_weight_portfolio_returns_block_bootstrap",
            "weights": "equal_weight_within_entry_date_then_equal_across_dates",
            "n": len(vals), "n_dates": len(dates),
            "mean_pct": float(statistics.mean(daily_means)),
            "ci95": block_ci,
            "ci_method": "circular_block_bootstrap_daily_means",
            "block_days": block, "iterations": iters, "seed": seed,
            "cost_basis": cost_label, "sample": sample_label,
        },
    }


def funnel_counts(trades: list) -> dict:
    st = Counter(t["status"] for t in trades)
    reasons = Counter()
    for t in trades:
        if t["status"] != RESOLVED:
            reasons["%s:%s" % (t["status"], t.get("exit_reason") or t.get("missing_reason") or "unknown")] += 1
    return {
        "selected": len(trades),
        "resolved": st.get(RESOLVED, 0),
        "open_censored": st.get(OPEN_CENSORED, 0),
        "missing_data": st.get(MISSING_DATA, 0),
        "no_fill": st.get(NO_FILL, 0),
        "non_resolved_reasons": dict(reasons),
        "note": "unresolved/missing returns are NULL, never 0; never dropped from selection.",
    }


def cost_sensitivity(resolved_rows: list, cfg: dict, key: str = "ret_net_pct") -> dict:
    vals = [float(r[key]) for r in resolved_rows if r.get(key) is not None]
    by = _by_date(resolved_rows, key)
    daily_means = [statistics.mean(by[d]) for d in sorted(by)] if by else []
    trade_mean = statistics.mean(vals) if vals else None
    daily_mean = statistics.mean(daily_means) if daily_means else None
    out = {}
    for bp in cfg.get("extra_cost_bp_grid", [0.0, 10.0, 20.0, 40.0, 62.172, 100.0]):
        bp_f = float(bp)
        out["extra_roundtrip_%s_bp" % bp_f] = {
            "extra_roundtrip_bp": bp_f,
            "trade_weighted_mean_pct": (trade_mean - bp_f / 100.0) if trade_mean is not None else None,
            "daily_equal_mean_pct": (daily_mean - bp_f / 100.0) if daily_mean is not None else None,
            "estimand_note": "baseline fees from cost_model + extra round-trip bp subtracted per trade",
        }
    return out


def _execution_grade_stats(trades: list, bundle: dict) -> dict:
    n_pg = sum(1 for t in trades if t.get("production_ready"))
    n_proxy = sum(1 for t in trades if not t.get("production_ready"))
    n_tot = len(trades)
    vwap_exact = sum(1 for t in trades
                     if str(t.get("vwap_source") or "") in _EXACT_VWAP_SOURCES
                     or str(t.get("vwap_source") or "").startswith("production_snapshot"))
    min1 = sum(1 for t in trades
               if "minute_path_not_1min" not in str(t.get("degrade_reasons") or "")
               and "entry_bar_missing" not in str(t.get("degrade_reasons") or ""))
    return {
        "production_ready": bool(n_pg > 0 and n_proxy == 0),
        "n_selected": n_tot,
        "n_production_grade": n_pg,
        "n_proxy_replay": n_proxy,
        "production_grade_ratio": (n_pg / n_tot) if n_tot else None,
        "proxy_ratio": (n_proxy / n_tot) if n_tot else None,
        "vwap_exact_n": vwap_exact,
        "vwap_exact_ratio": (vwap_exact / n_tot) if n_tot else None,
        "minute_path_1min_n": min1,
        "minute_path_1min_ratio": (min1 / n_tot) if n_tot else None,
        "manifest_complete": bool(bundle.get("manifest_complete", True)),
        "degrade_reasons": dict(Counter(
            x for t in trades for x in (t.get("degrade_reasons") or "").split("|") if x)),
        "note": "历史分钟缓存无 amount/VWAP 且无 1min 可成交路径；生产 decision 快照只对 failed 行保留 "
                "low/close/vwap，picked 行缺 bar 字段 ⇒ 入选交易入场棒取 30min 10:00 棒+VWAP 代理，"
                "退出价仍为 30min/日线代理 ⇒ 全部 proxy_replay；proxy 不得升级 production-grade。",
    }


def build_statistics(trades: list, selection: dict, bundle: dict, cfg: dict) -> dict:
    resolved = [t for t in trades if t["status"] == RESOLVED and t.get("ret_net_pct") is not None]
    stats = {
        "research_id": "OSC-PIT-REBUILD-1",
        "version_id": cfg.get("version_id"),
        "sample_window": [cfg.get("start_date"), cfg.get("end_date")],
        "fees": fee_rates("stock"),
        "funnel": funnel_counts(trades),
        "selection_funnel": {
            "pool_candidates_total": len(selection["logs"]),
            "selected_total": sum(1 for r in selection["logs"] if r["status"] == SELECTED),
            "rejected_before_selection_total": sum(1 for r in selection["logs"]
                                                   if r["status"] == REJECTED),
            "rejected_reason_counts": dict(Counter(
                r["reason"] for r in selection["logs"] if r["status"] == REJECTED)),
            "trading_days": len(selection["picks_by_date"]),
        },
        "execution_grade": _execution_grade_stats(trades, bundle),
        "min_commission_sensitivity": [
            min_commission_round_trip_pct(n) for n in
            cfg.get("min_commission_sensitivity_notionals", [10000, 30000, 50000, 100000])],
    }
    stats.update(estimand_block(resolved, cfg, "ret_net_pct", "resolved_only"))
    stats["cost_sensitivity"] = cost_sensitivity(resolved, cfg)
    # 成熟样本敏感性（剔除末端入场日期）
    mature_rows = [r for r in resolved if str(r["date"]) <= str(cfg.get("mature_end", "9999-12-31"))]
    stats["mature_sample_sensitivity"] = {
        "mature_end": cfg.get("mature_end"),
        "selected_before_mature_end": sum(1 for t in trades if str(t["date"]) <= str(cfg.get("mature_end"))),
        "resolved_before_mature_end": len(mature_rows),
        **estimand_block(mature_rows, cfg, "ret_net_pct", "resolved_entered_on_or_before_mature_end"),
    }
    # 按 pool_source 分层（FIX1/F6.2：生产快照归档池 vs 当前宇宙重建池）
    stats["by_pool_source"] = _pool_split_stats(trades, cfg)
    stats["pool_source_selected_counts"] = dict(Counter(
        str(t.get("pool_source") or "unknown") for t in trades))
    # 收益分时段（resolved 全样本）
    stats["returns_by_period_summary"] = returns_by_period_summary(trades, cfg)
    if bundle.get("reference"):
        stats["reference_numbers_for_acceptance_check"] = bundle["reference"]
    if bundle.get("legacy_sample_reconciliation"):
        stats["legacy_sample_reconciliation"] = bundle["legacy_sample_reconciliation"]
    return stats


# ═════════════════════════════ B4 收益时段分解 ═════════════════════════════

def additive_net_residual_pct(contrib_d0, contrib_overnight, contrib_d1, contrib_residual,
                              fee_drag_pct, net_ret_pct) -> float:
    """FIX1/F1：加和净收益残差 = 各段贡献(百分点, 统一 E 分母) + 费用拖累 − 净收益(%)。"""
    return float(contrib_d0) + float(contrib_overnight) + float(contrib_d1) \
        + float(contrib_residual) + float(fee_drag_pct) - float(net_ret_pct)


def decompose_trade_periods(trade: dict, view: MarketView) -> dict | None:
    """D 10:00 后 / 隔夜 / D+1 早盘 / 残余多日 分解；乘积恒等式可对账。"""
    if trade.get("status") != RESOLVED:
        return None
    code = str(trade["code"]); d0 = str(trade["date"]); entry = float(trade["entry"])
    ex = float(trade["exit_price"]); exit_date = str(trade["exit_date"])
    dv0 = view.day_view(code, d0)
    c0_close = dv0.get("close")
    cal = view.calendar
    i0 = view.cal_index.get(d0)
    if i0 is None or i0 + 1 >= len(cal):
        return None
    d1 = cal[i0 + 1]
    dv1 = view.day_view(code, d1)
    open1 = dv1.get("open")
    c1000_d1 = dv1.get("c1000")
    if not (c0_close and open1 and c1000_d1 and c0_close > 0 and open1 > 0 and c1000_d1 > 0):
        return None
    r_d0_after10 = c0_close / entry - 1.0
    r_overnight = open1 / c0_close - 1.0
    r_d1_morning = c1000_d1 / open1 - 1.0
    is_d1_pop = (exit_date == d1 and trade.get("exit_reason") == "pop_sell")
    if is_d1_pop:
        r_residual = 0.0
    else:
        r_residual = ex / c1000_d1 - 1.0
    compounded = (1 + r_d0_after10) * (1 + r_overnight) * (1 + r_d1_morning) * (1 + r_residual) - 1.0
    gross = ex / entry - 1.0
    net = float(trade["ret_net_pct"]) / 100.0
    # FIX1/F1：加和净收益口径（统一以入场价 E 为分母，百分点贡献）
    contrib_d0 = (c0_close - entry) / entry * 100.0
    contrib_overnight = (open1 - c0_close) / entry * 100.0
    contrib_d1 = (c1000_d1 - open1) / entry * 100.0
    contrib_residual = 0.0 if is_d1_pop else (ex - c1000_d1) / entry * 100.0
    gross_pct = gross * 100.0
    net_pct = net * 100.0
    fee_drag_pct = net_pct - gross_pct
    additive_sum = (contrib_d0 + contrib_overnight + contrib_d1 + contrib_residual
                    + fee_drag_pct)
    additive_residual = additive_net_residual_pct(
        contrib_d0, contrib_overnight, contrib_d1, contrib_residual, fee_drag_pct, net_pct)
    additive_net_reconciled = abs(additive_residual) <= 1e-7
    multiplicative_gross_reconciled = abs(compounded - gross) < 1e-9
    return {
        "date": d0, "code": code, "exit_date": exit_date,
        "exit_reason": trade.get("exit_reason"), "status": trade.get("status"),
        "entry_1000": entry, "d0_close": float(c0_close),
        "d1_open": float(open1), "d1_1000": float(c1000_d1), "exit_price": ex,
        "r_d0_after10_pct": r_d0_after10 * 100.0,
        "r_overnight_pct": r_overnight * 100.0,
        "r_d1_morning_pct": r_d1_morning * 100.0,
        "r_residual_multi_day_pct": r_residual * 100.0,
        "contrib_d0_after10_pct": contrib_d0,
        "contrib_overnight_pct": contrib_overnight,
        "contrib_d1_morning_pct": contrib_d1,
        "contrib_residual_pct": contrib_residual,
        "gross_ret_pct": gross_pct,
        "compounded_components_gross_pct": compounded * 100.0,
        "multiplicative_gross_reconciled": bool(multiplicative_gross_reconciled),
        "net_ret_pct": net_pct,
        "fee_drag_pct": fee_drag_pct,
        "additive_sum_pct": additive_sum,
        "additive_net_residual_pct": additive_residual,
        "additive_net_reconciled": bool(additive_net_reconciled),
        "reconciled": bool(additive_net_reconciled),
        "d0_close_source": dv0.get("close_source"),
        "d1_open_source": dv1.get("open_source"),
        "d1_1000_source": "30min_10:00" if dv1.get("has_1000") else "missing",
    }


def returns_by_period_summary(trades: list, cfg: dict) -> dict:
    rows = [r for r in trades if r.get("status") == RESOLVED]
    return {
        "n_resolved": len(rows),
        "n_not_resolved_excluded": len(trades) - len(rows),
        "note": "period decomposition uses resolved-only; unresolved not zero-filled.",
    }


# ═════════════════════════════ 版本可比性（D7） ═════════════════════════════

def ledger_version_of(entry_date: str) -> str:
    d = str(entry_date or "")
    if d < "2026-11-26":
        return "legacy(<2026-11-26)"
    if d < "2026-12-20":
        return "tcombo_v1(2026-11-26~2026-12-19)"
    return "tcombo_pop05(>=2026-12-20)"


def build_version_comparability(positions: dict, attribution: dict | None = None) -> dict:
    """按自然仿真账本版本分层；不同版本不可合并晋级。"""
    closed = (positions or {}).get("closed") or {}
    open_pos = (positions or {}).get("open") or {}
    groups = defaultdict(list)
    unversioned = 0
    for code, rec in closed.items():
        if not isinstance(rec, dict):
            continue
        ed = rec.get("entry_date")
        if not ed:
            unversioned += 1
            continue
        groups[ledger_version_of(ed)].append((code, rec))
    open_groups = defaultdict(list)
    for code, rec in open_pos.items():
        if not isinstance(rec, dict):
            continue
        open_groups[ledger_version_of(rec.get("entry_date"))].append((code, rec))

    def _ret(rec):
        try:
            entry = float(rec.get("entry_price"))
            ex = float(rec.get("exit_price"))
        except (TypeError, ValueError):
            return None
        if not (entry > 0 and ex > 0):
            return None
        return (ex / entry - 1.0) * 100.0

    rows = []
    for ver in sorted(groups):
        rets = [x for x in (_ret(r) for _, r in groups[ver]) if x is not None]
        rows.append({
            "version": ver, "status": "closed", "n": len(groups[ver]),
            "n_with_price": len(rets),
            "mean_price_ret_pct": statistics.mean(rets) if rets else None,
            "median_price_ret_pct": statistics.median(rets) if rets else None,
            "win_rate_pct": (sum(1 for x in rets if x > 0) / len(rets) * 100.0) if rets else None,
            "combinable_with_current": False,
            "non_combinable_reason": "buy/sell rules differ across versions; cannot pool into current-version performance",
            "version_rule": _version_rule(ver),
        })
    for ver in sorted(open_groups):
        rows.append({
            "version": ver, "status": "open_marks_not_final", "n": len(open_groups[ver]),
            "n_with_price": 0, "mean_price_ret_pct": None, "median_price_ret_pct": None,
            "win_rate_pct": None, "combinable_with_current": False,
            "non_combinable_reason": "open positions are marks at last close, not final performance",
            "version_rule": _version_rule(ver),
        })
    return {
        "rows": rows,
        "unversioned_closed": unversioned,
        "all_versions_combinable": False,
        "current_version_only": {
            "version": ledger_version_of("2026-12-20"),
            "note": "only current version may be discussed for current mechanism; sample far too small",
        },
        "attribution_reference": attribution.get("periods") if isinstance(attribution, dict) else None,
    }


def _version_rule(ver: str) -> str:
    if ver.startswith("legacy"):
        return "pop 3% / hold 5d / SL5 deep-only (pre-2026-11-26)"
    if ver.startswith("tcombo_v1"):
        return "weak<=40 pop2%/3d/-3% universal; mid pop3%/5d/SL5 deep; hot>60 pop5%"
    if ver.startswith("tcombo_pop05"):
        return "weak<=40 pop-0.5%/3d/-3% universal; mid/hot pop-0.5%/5d/SL5 deep"
    return "unknown"


# ═════════════════════════════ 组合对账（D8） ═════════════════════════════

def build_account_reconciliation(bundle: dict) -> dict:
    """账户权益/现金/持仓 vs OSC ledger：对账失败时禁止输出 OSC 精确收益率。"""
    eq = bundle.get("equity_daily_latest") or {}
    positions = bundle.get("positions") or {}
    attribution = bundle.get("attribution_summary") or {}
    daily = prepare_daily(bundle.get("daily") or {})
    if not eq:
        return {
            "rows": [{
                "check": "account_data_availability", "item": "equity_daily latest snapshot",
                "account_value": None, "ledger_or_expected": None, "difference": None,
                "status": "NO_ACCOUNT_DATA",
                "note": "无 equity_daily 账户快照，无法对账；禁止输出 OSC 精确收益率",
            }],
            "open_rows": [],
            "snapshot_reconciled": False,
            "cumulative_reconciled": False,
            "osc_exact_return_reported": False,
            "osc_exact_return_allowed": False,
            "unreconciled_gap_yuan": None,
            "note": "无 equity_daily 账户快照，未对账；禁止输出 OSC 精确收益率。",
        }
    open_pos = positions.get("open") or {}
    closed = positions.get("closed") or {}
    latest_date = eq.get("date") or (bundle.get("calendar") or [None])[-1]

    def close_of(code):
        p = daily.get(str(code))
        if not p or not latest_date:
            return None
        row = p["by_date"].get(str(latest_date))
        if row:
            return float(row[3])
        return float(p["closes"][-1]) if p["closes"] else None

    open_rows = []
    open_cost = 0.0
    open_mv = 0.0
    for code, rec in sorted(open_pos.items()):
        qty = int(rec.get("qty") or 0)
        cost_px = float(rec.get("entry_price") or 0)
        cl = close_of(code)
        mv = qty * cl if cl else None
        open_cost += qty * cost_px
        if mv is not None:
            open_mv += mv
        open_rows.append({
            "code": str(code), "entry_date": rec.get("entry_date"), "qty": qty,
            "entry_price": cost_px, "close_latest": cl, "cost_amount": qty * cost_px,
            "market_value_latest": mv,
            "unrealized_pct": ((cl / cost_px - 1.0) * 100.0) if (cl and cost_px > 0) else None,
        })
    acct_equity = float(eq.get("equity") or 0.0)
    acct_cash = float(eq.get("cash") or 0.0)
    acct_mv = float(eq.get("market_value") or 0.0)
    mv_diff = acct_mv - open_mv
    eq_identity = acct_equity - (acct_cash + acct_mv)
    # 已实现盈亏（账本逐笔，价格口径）
    realized = 0.0
    realized_n = 0
    realized_missing = 0
    for code, rec in closed.items():
        if not isinstance(rec, dict):
            continue
        try:
            qty = float(rec.get("exit_qty") or rec.get("qty") or 0)
            ep = float(rec.get("entry_price")); xp = float(rec.get("exit_price"))
        except (TypeError, ValueError):
            realized_missing += 1
            continue
        if qty <= 0 or ep <= 0 or xp <= 0:
            realized_missing += 1
            continue
        realized += (xp - ep) * qty
        realized_n += 1
    open_unrealized = sum(
        (r["market_value_latest"] - r["cost_amount"])
        for r in open_rows if r["market_value_latest"] is not None)
    ledger_realized = None
    pnl_est = None
    if isinstance(attribution, dict):
        per = attribution.get("periods") or {}
        try:
            ledger_realized = sum(float(per[k]["pnl_est"]) for k in per
                                  if k != "ALL" and per[k].get("pnl_est") is not None)
            pnl_est = float(per.get("ALL", {}).get("pnl_est")) if per.get("ALL", {}).get("pnl_est") is not None else None
        except (TypeError, ValueError):
            pass
    equity_first = bundle.get("equity_daily_first") or {}
    first_eq = float(equity_first.get("equity") or 0.0)
    equity_change = acct_equity - first_eq
    ledger_pnl_total = ((pnl_est if pnl_est is not None else (ledger_realized or 0.0)) + open_unrealized)
    cumulative_gap = equity_change - ledger_pnl_total
    # 是否对账
    snapshot_reconciled = abs(mv_diff) <= 1.0 and abs(eq_identity) <= 0.01
    cumulative_reconciled = abs(cumulative_gap) <= max(1000.0, abs(equity_change) * 0.01)
    rows = []
    rows.append({
        "check": "account_equity_identity", "item": "equity == cash + market_value",
        "account_value": acct_equity, "ledger_or_expected": acct_cash + acct_mv,
        "difference": eq_identity, "status": "reconciled" if abs(eq_identity) <= 0.01 else "UNRECONCILED",
        "note": "equity_daily latest snapshot",
    })
    rows.append({
        "check": "account_mv_vs_ledger_open_mv", "item": "market_value vs OSC ledger open positions",
        "account_value": acct_mv, "ledger_or_expected": open_mv,
        "difference": mv_diff, "status": "reconciled" if abs(mv_diff) <= 1.0 else "UNRECONCILED",
        "note": "ledger open qty × latest close (%s)" % latest_date,
    })
    rows.append({
        "check": "open_positions_unrealized", "item": "ledger open unrealized (price only, no fee)",
        "account_value": None, "ledger_or_expected": open_unrealized,
        "difference": None, "status": "info", "note": "not final performance",
    })
    rows.append({
        "check": "cumulative_equity_change_vs_ledger_pnl",
        "item": "equity change since first equity_daily vs ledger realized(pnl_est)+open unrealized",
        "account_value": equity_change, "ledger_or_expected": ledger_pnl_total,
        "difference": cumulative_gap,
        "status": "reconciled" if cumulative_reconciled else "UNRECONCILED",
        "note": "UNABRIDGED GAP: account change vs ledger PnL; 不可输出 OSC 精确收益率",
    })
    return {
        "rows": rows,
        "open_rows": open_rows,
        "snapshot_reconciled": bool(snapshot_reconciled),
        "cumulative_reconciled": bool(cumulative_reconciled),
        "osc_exact_return_reported": False,
        "osc_exact_return_allowed": bool(snapshot_reconciled and cumulative_reconciled),
        "unreconciled_gap_yuan": cumulative_gap,
        "note": ("账户快照可对平（现金+持仓=权益；市值=账本持仓市值），但自初始权益以来的"
                 "累计变动与账本已实现+浮动相差 %.2f 元 ⇒ 未逐笔对账，禁止输出 OSC 精确收益率，"
                 "仅作为风险线索。" % cumulative_gap) if not cumulative_reconciled else
                "账户与账本对账通过",
    }


# ═════════════════════════════ Manifest / 身份指纹 ═════════════════════════════

def sha256_file(path) -> str:
    h = hashlib.sha256()
    p = Path(path)
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def is_valid_sha256_hex(value) -> bool:
    """FIX2/F5.1：只接受 64 位小写十六进制 SHA256 字符串。"""
    return isinstance(value, str) and bool(_SHA256_HEX_RE.match(value))


def validate_input_manifest_hash(value, expected_sha256: str | None = None) -> bool:
    """FIX2/F5.1 审计口径：支持空、非法格式或与真实清单哈希不匹配的值均不通过。

    `None`/空串/非 64 位小写十六进制 → False；给了 `expected_sha256` 时必须逐字符相等。
    """
    if not is_valid_sha256_hex(value):
        return False
    if expected_sha256 is not None:
        if not is_valid_sha256_hex(expected_sha256):
            return False
        return value == expected_sha256
    return True


def resolve_input_manifest_sha256(bundle: dict) -> tuple[str | None, str | None]:
    """FIX2/F5.1：解析本次实际使用的冻结输入清单哈希，返回 (sha256 或 None, 失败原因或 None)。

    优先级：`freeze_info["manifest_sha256"]`（runner 对实际 frozen_input_manifest.json 的计算值），
    兼容旧字段 `freeze_manifest_sha256`，但两者同时存在必须同值（同源校验）。
    冻结模式已声明（freeze_root / freeze_info）而哈希缺失、格式非法、清单不可读或与
    清单实际文件哈希不一致时，返回 (None, 原因) —— 失败关闭，调用方不得产出 READY。
    """
    info = bundle.get("freeze_info") or {}
    declared = bool(bundle.get("freeze_root") or bundle.get("freeze_info"))
    info_sha = info.get("manifest_sha256")
    legacy_sha = bundle.get("freeze_manifest_sha256")
    error = None
    if info_sha is not None and legacy_sha is not None and info_sha != legacy_sha:
        error = "freeze_info.manifest_sha256 != freeze_manifest_sha256"
    if info.get("error"):
        error = error or ("freeze_manifest_error: %s" % info.get("error"))
    if bundle.get("freeze_manifest_error"):
        error = error or ("freeze_manifest_error: %s" % bundle.get("freeze_manifest_error"))
    if error:
        return None, error
    value = info_sha if info_sha is not None else legacy_sha
    if value is None or value == "":
        if declared:
            return None, "frozen_input_manifest_sha256_missing"
        return None, None  # 非冻结模式（合成/单测 bundle）：无清单属预期
    if not is_valid_sha256_hex(value):
        return None, "frozen_input_manifest_sha256_invalid_format"
    mpath = info.get("manifest_path") or bundle.get("freeze_manifest_path")
    if mpath:
        try:
            actual = sha256_file(mpath)
        except OSError as e:
            return None, "frozen_input_manifest_unreadable: %s: %s" % (type(e).__name__, e)
        if actual != value:
            return None, "frozen_input_manifest_sha256_mismatch"
    elif declared:
        return None, "frozen_input_manifest_path_missing"
    return value, None


def file_meta(path, role: str = "", event_date: str | None = None,
              visible_time: str | None = None) -> dict:
    p = Path(path)
    try:
        st = p.stat()
        return {"path": str(p), "role": role, "size": int(st.st_size),
                "sha256": sha256_file(p),
                "mtime_iso": datetime.fromtimestamp(st.st_mtime).isoformat(),
                "event_date": event_date, "visible_time": visible_time}
    except OSError:
        return {"path": str(p), "role": role, "size": None, "sha256": None,
                "mtime_iso": None, "event_date": event_date, "visible_time": visible_time}


def git_identity(root) -> dict:
    root = str(root)
    out = {"commit": None, "dirty": None, "status_porcelain": None, "error": None}
    try:
        cp = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"],
                            capture_output=True, text=True, timeout=15)
        out["commit"] = cp.stdout.strip() if cp.returncode == 0 else None
        st = subprocess.run(["git", "-C", root, "status", "--porcelain"],
                            capture_output=True, text=True, timeout=30)
        if st.returncode == 0:
            lines = [ln for ln in st.stdout.splitlines() if ln.strip()]
            out["dirty"] = bool(lines)
            out["status_porcelain"] = lines[:200]
            out["dirty_file_count"] = len(lines)
    except Exception as e:  # pragma: no cover
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return out


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def deterministic_digest(core_payload) -> str:
    return hashlib.sha256(canonical_json(core_payload).encode("utf-8")).hexdigest()


def json_safe(obj):
    """NaN/Inf → None；Path → str；递归清洗以便 strict JSON 落盘。"""
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, (int, str, bool)) or obj is None:
        return obj
    try:
        f = float(obj)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return str(obj)


def build_manifest(bundle: dict, cfg: dict, run_id: str, out_dir: Path,
                   artifacts: dict | None = None, created_at: str | None = None) -> dict:
    root = Path(bundle.get("root") or Path.cwd())
    code_files = bundle.get("code_files") or []
    input_records = bundle.get("input_records") or []
    env = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
    }
    manifest = {
        "research_id": "OSC-PIT-REBUILD-1",
        "version_id": cfg.get("version_id"),
        "run_id": run_id,
        "research_only": True,
        "production_change_authorized": False,
        "production_ready": False,
        "strategy": {
            "name": "osc_oversold_gap_confirm",
            "buy_version": "decision.evaluate@production(strict gap-held+close>prev+close>VWAP, gap_cap=8%, top_n=4, MIN_POOL=3)",
            "sell_version": "executor.build_morning_sell_plan + build_sell_plan (Tcombo pop -0.5%, weak<=40 3d/-3% universal, mid/hot 5d/SL5 deep-only)",
            "effective_range": [cfg.get("start_date"), cfg.get("end_date")],
            "config_hash": deterministic_digest(cfg),
        },
        "config": json_safe(cfg),
        "inputs": input_records,
        "code_files": code_files,
        "git": bundle.get("git_identity") or git_identity(root),
        "dirty_workspace_note": "dirty workspace still records sha256 for all critical code files",
        "decisions_as_of": "D 10:00 (10:00 bar close and earlier visible only)",
        "timezone": "Asia/Shanghai (local naive dates)",
        "calendar_alignment": "index_sh000001 trading days; prev_close must equal previous trading day",
        "run_params": {
            "random_seed": cfg.get("seed"),
            "bootstrap_methods": ["date_cluster_bootstrap_pooled_trades",
                                  "date_cluster_bootstrap_daily_means",
                                  "circular_block_bootstrap_daily_means"],
            "bootstrap_iterations": cfg.get("bootstrap_iters"),
            "block_days": cfg.get("block_days"),
            "top_n": cfg.get("top_n"), "gap_cap": cfg.get("gap_cap"),
            "fee_source": "core/cost_model.py",
        },
        "environment": env,
        "parent_revision": bundle.get("parent_revision"),
        "output_revision": run_id,
        "output_dir": str(out_dir),
        "created_at": created_at or datetime.now().isoformat(),
        "artifacts": artifacts or {},
    }
    manifest["manifest_digest"] = deterministic_digest({
        k: manifest[k] for k in (
            "research_id", "version_id", "run_id", "strategy", "config",
            "inputs", "code_files", "git", "run_params", "output_revision")
    })
    return manifest


# ═════════════════════════════ 预注册（P1） ═════════════════════════════

def build_preregistration(cfg: dict, bundle: dict) -> dict:
    ref = bundle.get("reference") or {}
    return {
        "prereg_id": cfg.get("prereg_id"),
        "research_id": "OSC-PIT-REBUILD-1",
        "version_id": cfg.get("version_id"),
        "frozen_before_results": True,
        "data_slice": {
            "window": [cfg.get("start_date"), cfg.get("end_date")],
            "as_of": "D 10:00 only; top4 frozen before any future path read",
            "universe": "full A-share universe (ST/delisting/BJ/B-shares excluded) per production prescreen",
            "pool": "production decision snapshot pool when available (2026-10-19..12-25), else reconstructed PIT daily pool",
            "bars": "archived production 10:00 snapshot pool/picks (picked rows lack bar fields → entry bar from 30min 10:00 bar with explicit proxy VWAP; failed rows carry exact snapshot fields for gate reproduction audit); non-snapshot dates use PIT daily pool + 30min 10:00 bar proxy VWAP",
            "calendar": "index_sh000001 trading days; prev_close freshness required",
            "data_grade_rule": "production_grade requires exact VWAP (amount/volume or production snapshot) AND 1min entry/exit path; otherwise proxy_replay, production_ready=false",
        },
        "sample_states": [SELECTED, RESOLVED, OPEN_CENSORED, MISSING_DATA, NO_FILL, REJECTED],
        "no_zero_fill_rule": "unresolved/missing returns remain NULL; never 0; never dropped from selection history",
        "production_rule_source": {
            "entry": "execution/auto/oversold_gap_confirm/decision.evaluate",
            "exit_params": "execution/auto/oversold_gap_confirm/executor.layered_exit_params",
            "morning_exit": "execution/auto/oversold_gap_confirm/executor.build_morning_sell_plan",
            "close_exit": "execution/auto/oversold_gap_confirm/executor.build_sell_plan",
        },
        "cost_model": {
            "source": "core/cost_model.py",
            "round_trip_bp": fee_rates()["round_trip_bp"],
            "fee_buy_bp": fee_rates()["fee_buy_bp"],
            "fee_sell_bp": fee_rates()["fee_sell_bp"],
            "min_commission_yuan": 5.0,
            "lot_size": 100,
            "extra_cost_sensitivity_bp": cfg.get("extra_cost_bp_grid"),
            "portfolio_slippage_bp_each_side": cfg.get("slippage_bp"),
        },
        "estimands": {
            "primary_trade_weighted": "mean net return per resolved trade; CI = date-cluster bootstrap pooled trades (matched)",
            "secondary_daily_equal_weight": "mean of daily equal-weight portfolio returns; CI = date-cluster bootstrap daily means (matched)",
            "time_block_sensitivity": "circular block bootstrap (block=%d) on daily equal-weight series" % int(cfg.get("block_days", 5)),
            "cost_sensitivity": "extra round-trip bp subtracted per trade at grid %s" % cfg.get("extra_cost_bp_grid"),
            "censor_rule": "resolved-only for performance; censored/missing counted and disclosed, never zero-filled",
        },
        "arms": [
            {"id": "B0_baseline", "purpose": "frozen current-version baseline",
             "hard_requirements": "current production rules unchanged; same PIT slice & fees"},
            {"id": "B1_fixed_d1_1000", "purpose": "separate buy-side entry from complex sell side",
             "hard_requirements": "only exit changed to D+1 10:00 close (T+1 earliest, halt/limit/missing honored)"},
            {"id": "B2_matched_control", "purpose": "test whether return comes from entry mechanism vs board/oversold/gap",
             "hard_requirements": "same date+board, |dev20 diff|<=%.2f, |gap diff|<=%.2f; nearest deterministic, no replacement; disclose match failures; same exit rules"
             % (cfg.get("match_max_dev20_diff"), cfg.get("match_max_gap_diff"))},
            {"id": "B3_pullback_limit", "purpose": "test whether chasing at 10:00 is necessary / can improve entry price",
             "hard_requirements": "same picks; limit = floor_cent(10:00 close*(1-%.3f)); fill iff post-10:00 low <= limit; no_fill kept with opportunity cost; same exits from fill day"
             % float(cfg.get("pullback_pct", 0.005))},
            {"id": "B4_period_decomp", "purpose": "decompose returns into D 10:00-after / overnight / D+1 morning / residual multi-day",
             "hard_requirements": "multiplicative components reconcile to gross exit/entry-1; fees reported separately; unresolved excluded and counted"},
        ],
        "oos_blocks": cfg.get("oos_blocks"),
        "economic_threshold": {
            "metric": "out-of-sample net trade-weighted mean and portfolio CI lower bound",
            "net_mean_pct_min": float(cfg.get("economic_threshold_net_pct", 0.20)),
            "ci95_lower_bound_gt_zero": True,
            "frozen_before_viewing_results": True,
            "note": "threshold frozen before running this rebuild; 0.20% ≈ 2.9× round-trip fee 0.069%",
        },
        "recovery_gate_conditions": [
            "oos_net_mean >= frozen economic threshold AND portfolio-estimand CI lower > 0",
            "stability across time blocks and market regimes (not a single terminal sample)",
            "natural forward same-version ledger matches rules/ledger/fees/fills",
            "data completeness & manifest complete, no unexplained version mixing",
            "then may request owner approval for small canary with separately frozen budget/stop/rollback",
            "30 days / 50 trades is only a minimum trace, NOT a statistical promotion criterion",
        ],
        "forbidden_actions": [
            "no parameter sweep (pop/stop/gap/sentiment/oversold)",
            "no optimal bucket/stock/date rule mining",
            "no merging legacy/v1/current ledgers for current-version verdict",
            "no auto pause/resume/canary or any real/paper order",
            "no production code/config change",
        ],
        "reference_values_not_targets": {
            "note": "old report / independent review / PIT proxy values are reference checks only; never hard-coded or fitted",
            "reference_loaded": bool(ref),
            "old_report_437_n": ref.get("old_report_n"),
            "independent_436_n": ref.get("independent_n"),
            "pit_proxy_mean": ref.get("pit_proxy_mean"),
        },
    }


def preregistration_bytes(prereg: dict) -> bytes:
    """确定性文件字节：file SHA256 即结果文件引用的预注册哈希（跨进程可复现）。"""
    return json.dumps(json_safe(prereg), ensure_ascii=False, indent=2,
                      allow_nan=False).encode("utf-8")


def preregistration_hash(prereg: dict) -> str:
    return hashlib.sha256(preregistration_bytes(prereg)).hexdigest()


def validate_arms_against_preregistration(cfg: dict, prereg: dict):
    allowed = [a["id"] for a in prereg.get("arms") or []]
    requested = list(cfg.get("arms") or [])
    extra = [a for a in requested if a not in allowed]
    if extra:
        raise ValueError("NEW_ARM_REQUIRES_NEW_REVISION: %s not in preregistration %s"
                         % (extra, prereg.get("prereg_id")))
    return allowed


# ═════════════════════════════ 机制臂（P1） ═════════════════════════════

def _arm_summary(rows: list, cfg: dict, arm_id: str, prereg_hash: str,
                 extra: dict | None = None) -> dict:
    resolved = [r for r in rows if r.get("status") == RESOLVED and r.get("ret_net_pct") is not None]
    st = estimand_block(resolved, cfg, "ret_net_pct", "resolved_only")
    tw = st.get("trade_weighted", {}) or {}
    dw = st.get("daily_equal_weight", {}) or {}
    out = {
        "arm": arm_id,
        "n_selected": len(rows),
        "n_resolved": len(resolved),
        "n_open_censored": sum(1 for r in rows if r.get("status") == OPEN_CENSORED),
        "n_missing_data": sum(1 for r in rows if r.get("status") == MISSING_DATA),
        "n_no_fill": sum(1 for r in rows if r.get("status") == NO_FILL),
        "trade_weighted_mean_net_pct": tw.get("mean_pct"),
        "trade_weighted_median_net_pct": tw.get("median_pct"),
        "win_rate_pct": tw.get("win_rate_pct"),
        "trade_weighted_ci95_low": (tw.get("ci95") or [None, None])[0],
        "trade_weighted_ci95_high": (tw.get("ci95") or [None, None])[1],
        "daily_equal_mean_net_pct": dw.get("mean_pct"),
        "daily_equal_ci95_low": (dw.get("ci95") or [None, None])[0],
        "daily_equal_ci95_high": (dw.get("ci95") or [None, None])[1],
        "ci_method_trade": tw.get("ci_method"),
        "ci_method_daily": dw.get("ci_method"),
        "estimand": "mean_net_return_per_resolved_trade",
        "data_grade": "proxy_replay",
        "production_ready": False,
        "preregistration_sha256": prereg_hash,
    }
    if extra:
        out.update(extra)
    return out


def _match_controls(selection_logs: list, picks_by_date: dict, view: MarketView,
                    cfg: dict) -> dict:
    """B2 匹配对照：同日同板块、dev20/缺口相近的未触发候选（确定性、不放回）。"""
    rows_by_date = defaultdict(list)
    for r in selection_logs:
        rows_by_date[r["date"]].append(r)
    max_dd = float(cfg.get("match_max_dev20_diff", 0.01))
    max_dg = float(cfg.get("match_max_gap_diff", 0.01))
    matches = {}
    match_fail = []
    match_reason_counts = Counter()
    for date in sorted(picks_by_date):
        day = picks_by_date[date]
        picks = day["picks"]
        pool = rows_by_date.get(date) or []
        controls = [r for r in pool if r["status"] == REJECTED and r.get("bar_ok")
                    and r.get("close") is not None and r.get("prev_close") not in (None, 0)
                    and r.get("reason") not in ("bar_missing", "gap_capped", "board_filtered",
                                                "below_top_n", "min_pool_fail",
                                                "missing_exact_1000", "no_minute_bars",
                                                "halted_no_daily")
                    and (not r.get("name") or "ST" not in str(r.get("name")).upper())]
        used = set()
        for p in picks:
            code = str(p["code"])
            sel = next((r for r in pool if str(r["code"]) == code), None)
            if sel is None or sel.get("dev20") is None or sel.get("gap10") is None:
                match_fail.append({"date": date, "code": code, "why": "selected_row_missing"})
                continue
            cands = []
            for c in controls:
                if str(c["code"]) in used:
                    continue
                if str(c.get("board")) != str(sel.get("board")):
                    continue
                try:
                    dd = abs(float(c["dev20"]) - float(sel["dev20"]))
                    dg = abs(float(c["gap10"]) - float(sel["gap10"]))
                except (TypeError, ValueError):
                    continue
                if dd <= max_dd and dg <= max_dg:
                    cands.append((dd + dg, dd, dg, str(c["code"]), c))
            if not cands:
                match_fail.append({"date": date, "code": code, "why": "no_control_within_tolerance"})
                continue
            cands.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
            score, dd, dg, ccode, crow = cands[0]
            used.add(ccode)
            matches[(date, code)] = {"control_code": ccode, "score": score,
                                     "dev20_diff": dd, "gap_diff": dg,
                                     "control_row": crow}
            match_reason_counts[str(crow.get("reason"))] += 1
    return {"matches": matches, "match_failed": match_fail,
            "matched_n": len(matches), "match_failed_n": len(match_fail),
            "control_reason_counts": dict(match_reason_counts)}


def _trade_from_selection_row(date, crow, temp, cfg, view) -> dict:
    code = str(crow["code"])
    base = {
        "date": date, "code": code, "name": crow.get("name", ""),
        "board": crow.get("board", ""), "prev_date": crow.get("prev_date"),
        "prev_close": float(crow["prev_close"]), "dev20": float(crow["dev20"]),
        "entry": float(crow["close"]), "temp": temp,
        "gap10": crow.get("gap10"), "data_grade": "proxy_replay",
        "production_ready": False,
    }
    return base


def build_paired_arm_stats(b0_rows: list, b1_rows: list, cfg: dict) -> dict:
    """FIX1/F2：B0 vs B1 共同样本配对推断（date+code 交易键，同一冻结 selected/入场/费用/切片）。

    - 全状态转移矩阵；
    - common_resolved / b0_only_resolved / b1_only_resolved / both_non_resolved；
    - 共同闭合逐笔差 paired_diff_i = ret_B1 - ret_B0；日期整簇 bootstrap（同时取同日两臂差值）；
    - 日等权配对敏感性（每日先在共同样本内等权，再按日期簇 bootstrap / 5日循环块）；
    - 非共同闭合清单（不补 0）+ 最佳/最差边界敏感性（用各自臂已观测极值做假设上/下界，不冒充真实值）。
    """
    m0 = {(str(r["date"]), str(r["code"])): r for r in b0_rows}
    m1 = {(str(r["date"]), str(r["code"])): r for r in b1_rows}
    keys = sorted(set(m0) | set(m1))
    trans = defaultdict(lambda: defaultdict(int))
    common = []
    b0_only = []
    b1_only = []
    both_non = []
    for k in keys:
        r0 = m0.get(k); r1 = m1.get(k)
        s0 = r0["status"] if r0 else "missing_row"
        s1 = r1["status"] if r1 else "missing_row"
        trans[s0][s1] += 1
        res0 = bool(r0 and s0 == RESOLVED and r0.get("ret_net_pct") is not None)
        res1 = bool(r1 and s1 == RESOLVED and r1.get("ret_net_pct") is not None)
        d, code = k
        if res0 and res1:
            common.append({
                "date": d, "code": code,
                "b0_ret_net_pct": float(r0["ret_net_pct"]),
                "b1_ret_net_pct": float(r1["ret_net_pct"]),
                "paired_diff_pct": float(r1["ret_net_pct"]) - float(r0["ret_net_pct"]),
                "b0_exit_reason": r0.get("exit_reason"), "b1_exit_reason": r1.get("exit_reason"),
            })
        elif res0 and not res1:
            b0_only.append({"date": d, "code": code, "b0_status": s0, "b1_status": s1,
                            "b0_ret_net_pct": float(r0["ret_net_pct"]),
                            "b1_reason": (r1 or {}).get("missing_reason")
                            or (r1 or {}).get("exit_reason") or s1})
        elif res1 and not res0:
            b1_only.append({"date": d, "code": code, "b1_status": s1, "b0_status": s0,
                            "b1_ret_net_pct": float(r1["ret_net_pct"]),
                            "b0_reason": (r0 or {}).get("missing_reason")
                            or (r0 or {}).get("exit_reason") or s0})
        else:
            both_non.append({"date": d, "code": code, "b0_status": s0, "b1_status": s1,
                             "b0_reason": (r0 or {}).get("missing_reason") or (r0 or {}).get("exit_reason"),
                             "b1_reason": (r1 or {}).get("missing_reason") or (r1 or {}).get("exit_reason")})
    iters = int(cfg.get("bootstrap_iters", 4000))
    seed = int(cfg.get("seed", 20261226))
    block = int(cfg.get("block_days", 5))
    by_date = defaultdict(list)
    for x in common:
        by_date[x["date"]].append(x["paired_diff_pct"])
    diffs = [x["paired_diff_pct"] for x in common]
    primary = {
        "estimand": "mean(ret_net_pct_B1 - ret_net_pct_B0) over common resolved trades",
        "n": len(diffs), "n_dates": len(by_date),
        "mean_pct": statistics.mean(diffs) if diffs else None,
        "median_pct": statistics.median(diffs) if diffs else None,
        "std_pct": statistics.stdev(diffs) if len(diffs) > 1 else (0.0 if diffs else None),
        "win_rate_b1_better_pct": (sum(1 for v in diffs if v > 0) / len(diffs) * 100.0
                                   if diffs else None),
        "ci95": bootstrap_ci(by_date, "trade_cluster", iters, seed) if diffs else None,
        "ci_method": "date_cluster_bootstrap_pooled_paired_diffs",
        "date_cluster": "entry date (trade.date); resample dates with replacement and pool all same-date B1-B0 diffs",
        "iterations": iters, "seed": seed,
    }
    daily_series = {d: [statistics.mean(v)] for d, v in by_date.items()}
    daily_mean = statistics.mean(v[0] for v in daily_series.values()) if daily_series else None
    daily_sens = {
        "estimand": "mean over dates of daily_equal_weight paired_diff (within common resolved)",
        "n": len(diffs), "n_dates": len(daily_series),
        "mean_pct": daily_mean,
        "median_pct": statistics.median([v[0] for v in daily_series.values()]) if daily_series else None,
        "ci95": bootstrap_ci(daily_series, "daily_cluster", iters, seed) if daily_series else None,
        "ci_method": "date_cluster_bootstrap_daily_means",
        "block_ci95": bootstrap_ci(daily_series, "circular_block", iters, seed, block=block)
        if daily_series else None,
        "block_days": block,
    }
    # 最佳/最差边界敏感性（仅对“一侧闭合另一侧非闭合”的样本用臂内观测极值做假设界，不补 0）
    def _res_vals(rows, which):
        return [float(r["ret_net_pct"]) for r in rows
                if r.get("status") == RESOLVED and r.get("ret_net_pct") is not None]
    b0_all = _res_vals(b0_rows, "b0")
    b1_all = _res_vals(b1_rows, "b1")
    boundary = {
        "n_common_resolved": len(common),
        "n_b0_only_resolved": len(b0_only),
        "n_b1_only_resolved": len(b1_only),
        "n_both_non_resolved": len(both_non),
        "hypothetical_only": True,
        "note": ("边界敏感性把非共同闭合臂代入各自臂已观测收益的 min/max 形成 best/worst 假设界；"
                 "不是真实配对收益、不得当作观测值，也不把缺失填 0。"),
    }
    if diffs and b1_all and b0_all:
        lo_parts = list(diffs); hi_parts = list(diffs)
        for x in b0_only:
            lo_parts.append(min(b1_all) - x["b0_ret_net_pct"])
            hi_parts.append(max(b1_all) - x["b0_ret_net_pct"])
        for x in b1_only:
            lo_parts.append(x["b1_ret_net_pct"] - max(b0_all))
            hi_parts.append(x["b1_ret_net_pct"] - min(b0_all))
        boundary.update({
            "n_terms": len(lo_parts),
            "lower_bound_mean_pct": statistics.mean(lo_parts),
            "upper_bound_mean_pct": statistics.mean(hi_parts),
            "b1_resolved_min_pct": min(b1_all), "b1_resolved_max_pct": max(b1_all),
            "b0_resolved_min_pct": min(b0_all), "b0_resolved_max_pct": max(b0_all),
        })
    return {
        "pair": "B1_fixed_d1_1000 minus B0_baseline",
        "trade_key": "date+code (same frozen selected set, entry, fees, PIT slice)",
        "selected_n_b0": len(b0_rows), "selected_n_b1": len(b1_rows),
        "transition_matrix": {k: dict(v) for k, v in trans.items()},
        "common_resolved": len(common),
        "b0_only_resolved": len(b0_only),
        "b1_only_resolved": len(b1_only),
        "both_non_resolved": len(both_non),
        "paired_primary": primary,
        "paired_daily_equal_sensitivity": daily_sens,
        "non_common_list": b0_only + b1_only + both_non,
        "boundary_sensitivity": boundary,
        "reference_retracted": ("首轮报告中用 B0/B1 不同 resolved 条件均值差描述的“改善约 +0.41pp”"
                                "与“单臂 CI 跨 0 即差异不显著”已撤回；仅配对差 CI 可作差异结论，"
                                "CI 跨 0 只能表述为未检出明确差异，不能证明无差异。"),
        "preregistration_seed": seed, "bootstrap_iterations": iters,
        "date_cluster_definition": "entry date (trade.date)",
    }


def run_mechanism_arms(bundle: dict, cfg: dict, view: MarketView, selection: dict,
                       trades: list, prereg_hash: str) -> dict:
    sent_ma = bundle.get("sent_ma") or {}
    allowed = validate_arms_against_preregistration(cfg, bundle.get("_prereg") or {})
    requested = list(cfg.get("arms") or [])
    for a in requested:
        if a not in allowed:
            raise ValueError("arm not in preregistration: %s" % a)
    picks_by_date = selection["picks_by_date"]
    arm_rows = {}

    # B0 baseline
    arm_rows["B0_baseline"] = _arm_summary(trades, cfg, "B0_baseline", prereg_hash)

    # B1 fixed D+1 10:00 exit
    b1_rows = []
    for pdate in sorted(picks_by_date):
        day = picks_by_date[pdate]
        prev_date = day["prev_date"]
        temp = sent_ma.get(prev_date)
        temp = float(temp) if temp is not None and math.isfinite(float(temp)) else None
        for p in day["picks"]:
            code = str(p["code"])
            tr = next((t for t in trades if t["date"] == pdate and t["code"] == code), None)
            if tr is None:
                continue
            row = dict(tr)
            if tr["status"] == NO_FILL or tr.get("entry") is None:
                b1_rows.append(row)
                continue
            sim = simulate_fixed_d1_1000(tr, view, cfg)
            row.update({"status": sim["status"], "exit_date": sim["exit_date"],
                        "exit_price": sim["exit_price"], "exit_reason": sim["exit_reason"],
                        "held_days": sim["held_days"], "missing_reason": sim["missing_reason"]})
            if sim["status"] == RESOLVED:
                row["gross_ret_pct"] = (float(sim["exit_price"]) / float(tr["entry"]) - 1.0) * 100.0
                row["ret_net_pct"] = net_return_pct(float(tr["entry"]), float(sim["exit_price"]))
            else:
                row["gross_ret_pct"] = None
                row["ret_net_pct"] = None
            b1_rows.append(row)
    paired_b1 = build_paired_arm_stats(trades, b1_rows, cfg)
    _pp = paired_b1["paired_primary"]
    _pd = paired_b1["paired_daily_equal_sensitivity"]
    arm_rows["B1_fixed_d1_1000"] = _arm_summary(
        b1_rows, cfg, "B1_fixed_d1_1000", prereg_hash,
        extra={
            "paired_with": "B0_baseline",
            "transition_matrix": json.dumps(paired_b1["transition_matrix"], ensure_ascii=False),
            "common_resolved_n": paired_b1["common_resolved"],
            "b0_only_resolved_n": paired_b1["b0_only_resolved"],
            "b1_only_resolved_n": paired_b1["b1_only_resolved"],
            "both_non_resolved_n": paired_b1["both_non_resolved"],
            "paired_diff_mean_pct": _pp["mean_pct"],
            "paired_diff_median_pct": _pp["median_pct"],
            "paired_diff_std_pct": _pp["std_pct"],
            "paired_diff_win_rate_b1_better_pct": _pp["win_rate_b1_better_pct"],
            "paired_diff_ci95_low": (_pp["ci95"] or [None, None])[0],
            "paired_diff_ci95_high": (_pp["ci95"] or [None, None])[1],
            "paired_diff_ci_method": _pp["ci_method"],
            "paired_daily_equal_mean_pct": _pd["mean_pct"],
            "paired_daily_equal_ci95_low": (_pd["ci95"] or [None, None])[0],
            "paired_daily_equal_ci95_high": (_pd["ci95"] or [None, None])[1],
            "paired_non_common_n": len(paired_b1["non_common_list"]),
            "paired_boundary_lower_mean_pct": paired_b1["boundary_sensitivity"].get("lower_bound_mean_pct"),
            "paired_boundary_upper_mean_pct": paired_b1["boundary_sensitivity"].get("upper_bound_mean_pct"),
        })

    # B2 matched control
    mc = _match_controls(selection["logs"], picks_by_date, view, cfg)
    b2_rows = []
    paired = []
    for (date, code), m in sorted(mc["matches"].items()):
        trade = next((t for t in trades if t["date"] == date and t["code"] == code), None)
        if trade is None:
            continue
        prev_date = picks_by_date[date]["prev_date"]
        temp = sent_ma.get(prev_date)
        temp = float(temp) if temp is not None and math.isfinite(float(temp)) else None
        crow = m["control_row"]
        ctr = _trade_from_selection_row(date, crow, temp, cfg, view)
        # 控制组同样排除涨停封死（no_fill）
        if locked_limit_up({"low": crow.get("low"), "high": crow.get("high"),
                            "close": crow.get("close")},
                           float(crow["prev_close"]), str(crow["code"]), crow.get("name", "")):
            ctr.update({"status": NO_FILL, "exit_reason": "entry_no_fill_limit_up",
                        "ret_net_pct": None})
        else:
            sim = simulate_exit(ctr, view, cfg)
            ctr.update({"status": sim["status"], "exit_date": sim["exit_date"],
                        "exit_price": sim["exit_price"], "exit_reason": sim["exit_reason"],
                        "ret_net_pct": (net_return_pct(float(ctr["entry"]), float(sim["exit_price"]))
                                        if sim["status"] == RESOLVED else None)})
        ctr["matched_to"] = code
        b2_rows.append(ctr)
        if trade.get("status") == RESOLVED and trade.get("ret_net_pct") is not None and \
           ctr.get("status") == RESOLVED and ctr.get("ret_net_pct") is not None:
            paired.append({"date": date, "code": code,
                           "trade_ret": float(trade["ret_net_pct"]),
                           "control_ret": float(ctr["ret_net_pct"]),
                           "diff": float(trade["ret_net_pct"]) - float(ctr["ret_net_pct"])})
    by_date_diff = defaultdict(list)
    for x in paired:
        by_date_diff[x["date"]].append(x["diff"])
    paired_mean = statistics.mean(x["diff"] for x in paired) if paired else None
    paired_ci = bootstrap_ci(by_date_diff, "trade_cluster",
                             int(cfg.get("bootstrap_iters", 4000)),
                             int(cfg.get("seed", 20261226))) if paired else None
    arm_rows["B2_matched_control"] = _arm_summary(
        b2_rows, cfg, "B2_matched_control", prereg_hash,
        extra={
            "matched_pairs": mc["matched_n"],
            "match_failed": mc["match_failed_n"],
            "match_failed_details": mc["match_failed"][:50],
            "control_reason_counts": mc["control_reason_counts"],
            "paired_n_resolved_both": len(paired),
            "paired_diff_mean_pct": paired_mean,
            "paired_diff_ci95_low": (paired_ci or [None, None])[0],
            "paired_diff_ci95_high": (paired_ci or [None, None])[1],
            "paired_estimand": "mean(trade_net_ret - matched_control_net_ret) for resolved pairs",
        })

    # B3 pullback limit
    b3_rows = []
    no_fill_count = 0
    opp_costs = []
    for t in trades:
        if t.get("selection_rank") is None:
            continue
        date = t["date"]; code = t["code"]
        dv = view.day_view(code, date)
        row = dict(t)
        if t["status"] == NO_FILL or t.get("entry") is None:
            b3_rows.append(row)
            continue
        entry_ref = float(t["entry"])
        limit_px = _round_cent(entry_ref * (1.0 - float(cfg.get("pullback_pct", 0.005))))
        path_low = dv.get("path_low_post1000")
        path_res = dv.get("path_resolution")
        if path_low is None:
            row.update({"status": MISSING_DATA, "missing_reason": "no_post_1000_path_data",
                        "b3_limit_price": limit_px, "b3_filled": False,
                        "ret_net_pct": None})
            b3_rows.append(row)
            continue
        if float(path_low) <= limit_px + 1e-9:
            filled = dict(t)
            filled["entry"] = limit_px
            filled["b3_limit_price"] = limit_px
            filled["b3_filled"] = True
            filled["b3_path_low"] = path_low
            filled["b3_path_resolution"] = path_res
            sim = simulate_exit(filled, view, cfg)
            filled.update({"status": sim["status"], "exit_date": sim["exit_date"],
                           "exit_price": sim["exit_price"], "exit_reason": sim["exit_reason"],
                           "exit_leg": sim["exit_leg"], "held_days": sim["held_days"],
                           "missing_reason": sim["missing_reason"]})
            if sim["status"] == RESOLVED:
                filled["gross_ret_pct"] = (float(sim["exit_price"]) / limit_px - 1.0) * 100.0
                filled["ret_net_pct"] = net_return_pct(limit_px, float(sim["exit_price"]))
            else:
                filled["gross_ret_pct"] = None
                filled["ret_net_pct"] = None
            b3_rows.append(filled)
        else:
            no_fill_count += 1
            row.update({"status": NO_FILL, "exit_reason": "no_fill_limit_not_touched",
                        "b3_limit_price": limit_px, "b3_filled": False,
                        "b3_path_low": path_low, "b3_path_resolution": path_res,
                        "ret_net_pct": None, "exit_date": None, "exit_price": None})
            if t.get("status") == RESOLVED and t.get("ret_net_pct") is not None:
                opp = float(t["ret_net_pct"])
                row["opportunity_cost_ret_pct"] = opp
                opp_costs.append(opp)
            b3_rows.append(row)
    arm_rows["B3_pullback_limit"] = _arm_summary(
        b3_rows, cfg, "B3_pullback_limit", prereg_hash,
        extra={
            "limit_pct": float(cfg.get("pullback_pct", 0.005)),
            "fill_rate_pct": (sum(1 for r in b3_rows if r.get("b3_filled")) /
                              max(1, sum(1 for r in b3_rows if r.get("b3_filled") is not None)) * 100.0),
            "n_filled": sum(1 for r in b3_rows if r.get("b3_filled")),
            "n_no_fill_limit_not_touched": no_fill_count,
            "opportunity_cost_n": len(opp_costs),
            "opportunity_cost_mean_ret_pct": statistics.mean(opp_costs) if opp_costs else None,
            "opportunity_cost_note": "unfilled opportunity cost = counterfactual B0 net return of same pick",
        })

    # B4 period decomposition
    period_rows = []
    unresolved_excluded = 0
    for t in trades:
        if t["status"] != RESOLVED:
            unresolved_excluded += 1
            continue
        dec = decompose_trade_periods(t, view)
        if dec is None:
            unresolved_excluded += 1
            continue
        period_rows.append(dec)
    additive_keys = ("contrib_d0_after10_pct", "contrib_overnight_pct",
                     "contrib_d1_morning_pct", "contrib_residual_pct", "fee_drag_pct")
    additive_means = {}
    for k in additive_keys:
        vals = [float(r[k]) for r in period_rows if r.get(k) is not None]
        additive_means[k] = statistics.mean(vals) if vals else None
    mult_keys = ("r_d0_after10_pct", "r_overnight_pct", "r_d1_morning_pct",
                 "r_residual_multi_day_pct", "gross_ret_pct", "fee_drag_pct", "net_ret_pct")
    mult_means = {}
    for k in mult_keys:
        vals = [float(r[k]) for r in period_rows if r.get(k) is not None]
        mult_means[k] = statistics.mean(vals) if vals else None
    residuals_abs = [abs(float(r["additive_net_residual_pct"])) for r in period_rows]
    mult_res_abs = [abs(float(r["compounded_components_gross_pct"]) - float(r["gross_ret_pct"]))
                    for r in period_rows]
    b4_summary = {
        "n_decomposed": len(period_rows),
        "n_unresolved_excluded": unresolved_excluded,
        "f1_tolerance_pct": 1e-7,
        "all_reconciled": bool(all(r["additive_net_reconciled"] for r in period_rows))
        if period_rows else True,
        "all_additive_net_reconciled": bool(all(r["additive_net_reconciled"]
                                                for r in period_rows)) if period_rows else True,
        "all_multiplicative_gross_reconciled": bool(
            all(r["multiplicative_gross_reconciled"] for r in period_rows)) if period_rows else True,
        "max_abs_additive_net_residual_pct": max(residuals_abs) if residuals_abs else None,
        "mean_additive_net_residual_pct": (statistics.mean(
            [float(r["additive_net_residual_pct"]) for r in period_rows]) if period_rows else None),
        "max_abs_multiplicative_gross_residual_pct": max(mult_res_abs) if mult_res_abs else None,
        "mean_components_pct": additive_means,
        "mean_additive_components_pct": additive_means,
        "mean_multiplicative_components_pct": mult_means,
        "mean_net_ret_pct": mult_means.get("net_ret_pct"),
        "sum_additive_component_means_pct": (
            sum(v for v in [additive_means.get(k) for k in additive_keys] if v is not None)
            if period_rows else None),
        "reconciliation_definition": (
            "reconciled = additive_net_reconciled: "
            "contrib_d0_after10_pct + contrib_overnight_pct + contrib_d1_morning_pct + "
            "contrib_residual_pct + fee_drag_pct == net_ret_pct within 1e-7 pp; "
            "multiplicative_gross_reconciled is a separate gross-only check"),
    }
    _b4_extra = dict(b4_summary)
    for _k, _v in (b4_summary.get("mean_additive_components_pct") or {}).items():
        _b4_extra["mean_comp_" + _k] = _v
    for _k, _v in (b4_summary.get("mean_multiplicative_components_pct") or {}).items():
        _b4_extra["mean_mult_comp_" + _k] = _v
    arm_rows["B4_period_decomp"] = _arm_summary(
        trades, cfg, "B4_period_decomp", prereg_hash, extra=_b4_extra)
    return {"arm_rows": arm_rows, "b1_rows": b1_rows, "b2_rows": b2_rows,
            "b3_rows": b3_rows, "b4_returns_by_period_rows": period_rows,
            "b4_summary": b4_summary,
            "paired_b1_b0": paired_b1,
            "arm_order": requested,
            "preregistration_sha256": prereg_hash}


# ═════════════════════════════ 组合仿真（P2.2） ═════════════════════════════

def _daily_return_ci(daily_rows: list, cfg: dict):
    """事件组合日收益自身匹配 CI（按日期重抽日均收益；FIX1/F3）。"""
    by = {}
    for r in daily_rows:
        v = r.get("daily_return_pct")
        if v is not None and math.isfinite(float(v)):
            by[str(r["date"])] = [float(v)]
    if not by:
        return None
    return bootstrap_ci(by, "daily_cluster",
                        int(cfg.get("bootstrap_iters", 4000)),
                        int(cfg.get("seed", 20261226)))


def run_portfolio_replay(bundle: dict, cfg: dict, view: MarketView,
                         selection: dict, trades: list,
                         allow_limit_up_fill_keys=None) -> dict:
    """事件驱动组合仿真：现金/预算/整手/最低佣金/滑点/涨跌停/停牌/T+1/生产买卖纯函数。

    FIX1/F5：落盘所需原始审计字段（fills/daily/closed/no_fill/open 明细）全部在此生成。
    allow_limit_up_fill_keys: 仅 F6 敏感性 S1 使用（对 low<high=close 的涨停代理单假设可成交）。
    """
    allow_lu = set(allow_limit_up_fill_keys or [])
    calendar = [d for d in view.calendar
                if str(cfg.get("start_date")) <= d <= str(cfg.get("end_date"))]
    cal_index = view.cal_index
    picks_by_date = selection["picks_by_date"]
    sent_ma = bundle.get("sent_ma") or {}
    meta = bundle.get("meta") or {}
    initial_cash = float(cfg.get("portfolio_initial_cash", 500000.0))
    single_budget = float(cfg.get("single_budget", 100000.0))
    daily_budget = float(cfg.get("daily_budget", 400000.0))
    headroom = float(cfg.get("cash_headroom", 0.95))
    min_lot = int(cfg.get("min_lot", 100))
    slippage_bp = float(cfg.get("slippage_bp", 10.0))
    b0_map = {(t["date"], t["code"]): t for t in trades}

    cash = initial_cash
    positions = {}  # code -> rec
    fills = []
    daily_rows = []
    closed_trades = []
    no_fill_rows = []
    seq = 0
    peak_equity = initial_cash

    def _next_seq():
        nonlocal seq
        seq += 1
        return seq

    def sell_position(rec, date, px_ref, reason, leg, price_source):
        nonlocal cash
        code = rec["code"]
        qty = int(rec["qty"])
        px = _round_cent(px_ref * (1.0 - slippage_bp / 10000.0))
        notional = px * qty
        fee = fee_yuan(notional, "SELL")
        cash += notional - fee
        realized = (notional - fee) - rec["cost_gross"] - rec["entry_fee"]
        fill = {
            "seq": _next_seq(), "date": date, "code": code, "side": "SELL",
            "qty": qty, "price": px, "price_ref": px_ref, "notional": notional,
            "fee": fee, "cash_after": cash, "position_qty_after": 0,
            "reason": reason, "exit_leg": leg, "price_source": price_source,
        }
        fills.append(fill)
        i0 = cal_index.get(rec["entry_date"]); i1 = cal_index.get(date)
        held_days = (i1 - i0) if (i0 is not None and i1 is not None) else None
        closed_trades.append({
            "code": code, "entry_date": rec["entry_date"], "exit_date": date,
            "qty": qty, "entry_fill_price": rec["entry_fill_price"],
            "exit_fill_price": px,
            "buy_notional": rec["cost_gross"], "sell_notional": notional,
            "buy_fee": rec["entry_fee"], "sell_fee": fee,
            "pnl_yuan": realized,
            "ret_net_pct": realized / rec["cost_gross"] * 100.0 if rec["cost_gross"] > 0 else None,
            "holding_days": held_days,
            "exit_reason": reason, "exit_leg": leg,
        })
        del positions[code]

    for date in calendar:
        prev_date = prev_trading_day(view.calendar, date)
        temp = sent_ma.get(prev_date) if prev_date else None
        temp = float(temp) if temp is not None and math.isfinite(float(temp)) else None
        # ── 10:00 早盘卖（T+1 起，days_held==0）──
        if positions:
            book_open = {}
            morning_highs = {}
            for code, rec in positions.items():
                dv = view.day_view(code, date)
                if not dv["traded"] or not dv["has_1000"]:
                    continue
                if dv.get("price_adjustment_mismatch"):
                    continue
                r = dict(rec)
                r["days_held"] = 0 if rec["entry_date"] < date else rec.get("days_held", 0)
                book_open[code] = r
                morning_highs[code] = dv["h1000"]
            if book_open:
                mplan = call_production_morning_plan(book_open, morning_highs, date)
                for row in mplan:
                    if row.get("reason") == "pop_sell":
                        code = row["code"]
                        dv = view.day_view(code, date)
                        rec = positions.get(code)
                        if rec is None or rec["entry_date"] == date:
                            continue
                        if locked_limit_down_1000(dv, dv["prev_close"], code,
                                                  (meta.get(code) or {}).get("name", "")):
                            fills.append({"seq": _next_seq(), "date": date, "code": code,
                                          "side": "SELL_BLOCKED", "reason": "limit_down_locked_1000",
                                          "qty": rec["qty"], "price": None, "price_ref": None,
                                          "notional": 0.0, "fee": 0.0, "cash_after": cash,
                                          "position_qty_after": rec["qty"]})
                            continue
                        sell_position(rec, date, dv["c1000"], "pop_sell", "pop",
                                      "10:00_close_proxy")
        # ── 10:00 买（冻结 picks；生产 build_buy_plan 定数量/整手/预算）──
        day_picks = (picks_by_date.get(date) or {}).get("picks") or []
        if day_picks:
            buy_picks = []
            for p in day_picks:
                code = str(p["code"])
                tr = b0_map.get((date, code))
                if tr is None:
                    continue
                if tr.get("entry") is None:
                    no_fill_rows.append({"date": date, "code": code,
                                         "reason": "entry_bar_missing",
                                         "opportunity_cost_ret_pct": None})
                    continue
                bar_entry = {"low": tr.get("low"), "high": tr.get("high"),
                             "close": tr.get("close") if tr.get("close") is not None
                             else tr.get("entry")}
                locked = locked_limit_up(bar_entry, float(tr["prev_close"]), code,
                                         tr.get("name", ""))
                if locked and (date, code) not in allow_lu:
                    b0r = (b0_map.get((date, code)) or {}).get("ret_net_pct")
                    no_fill_rows.append({"date": date, "code": code,
                                         "reason": "entry_no_fill_limit_up",
                                         "opportunity_cost_ret_pct": b0r})
                    continue
                if code in positions:
                    b0r = (b0_map.get((date, code)) or {}).get("ret_net_pct")
                    no_fill_rows.append({"date": date, "code": code,
                                         "reason": "already_held_position_no_pyramiding",
                                         "opportunity_cost_ret_pct": b0r})
                    continue
                buy_picks.append({"code": code, "gap": p.get("gap"),
                                  "price": float(tr["entry"])})
            if buy_picks:
                pos_view = {c: {"qty": int(r["qty"]),
                                "available": int(r["qty"]) if r["entry_date"] < date else 0,
                                "cost": r["entry_fill_price"]}
                            for c, r in positions.items()}
                if cash > 0:
                    cash_budget = min(max(0.0, daily_budget), max(0.0, cash))
                    plan = call_production_buy_plan(
                        buy_picks, pos_view, cash_budget, single_budget,
                        min_lot=min_lot, cash_headroom=headroom)
                else:
                    plan = []
                planned_codes = set()
                for rc in plan:
                    code = rc["code"]
                    planned_codes.add(code)
                    qty = int(rc.get("qty_place") or 0)
                    if qty < min_lot or rc.get("defer_reason"):
                        b0r = (b0_map.get((date, code)) or {}).get("ret_net_pct")
                        no_fill_rows.append({"date": date, "code": code,
                                             "reason": rc.get("defer_reason") or "below_min_lot",
                                             "opportunity_cost_ret_pct": b0r})
                        continue
                    ref_px = float(rc["price"])
                    fill_px = _round_cent(ref_px * (1.0 + slippage_bp / 10000.0))
                    notional = fill_px * qty
                    fee = fee_yuan(notional, "BUY")
                    if notional + fee > cash + 1e-6:
                        no_fill_rows.append({"date": date, "code": code,
                                             "reason": "cash_insufficient_after_slippage_and_fee",
                                             "opportunity_cost_ret_pct":
                                                 (b0_map.get((date, code)) or {}).get("ret_net_pct")})
                        continue
                    cash -= notional + fee
                    tr = b0_map.get((date, code)) or {}
                    positions[code] = {
                        "code": code, "entry_date": date, "entry_price": fill_px,
                        "entry_fill_price": fill_px,
                        "ref_price": ref_px, "qty": qty, "cost_gross": notional,
                        "entry_fee": fee, "dev20": tr.get("dev20"), "temp": temp,
                        "days_held": 0, "last_close": fill_px,
                        "board": tr.get("board", ""),
                    }
                    fills.append({"seq": _next_seq(), "date": date, "code": code,
                                  "side": "BUY", "qty": qty, "price": fill_px,
                                  "price_ref": ref_px, "notional": notional, "fee": fee,
                                  "cash_after": cash, "position_qty_after": qty,
                                  "reason": "picked"})
                for p in day_picks:
                    code = str(p["code"])
                    if code not in planned_codes and code not in positions:
                        if not any(nf["date"] == date and nf["code"] == code for nf in no_fill_rows):
                            b0r = (b0_map.get((date, code)) or {}).get("ret_net_pct")
                            no_fill_rows.append({"date": date, "code": code,
                                                 "reason": "not_in_buy_plan",
                                                 "opportunity_cost_ret_pct": b0r})
        # ── 14:50 收盘止损/到期（T+1 起）──
        if positions:
            book_open = {}
            prices = {}
            views = {}
            for code, rec in positions.items():
                if rec["entry_date"] >= date:
                    continue
                dv = view.day_view(code, date)
                if not dv["traded"] or dv["close"] is None:
                    continue
                if dv.get("price_adjustment_mismatch"):
                    continue
                _dec, executor, _pre = production_modules()
                dh = executor._days_held_by_calendar(rec["entry_date"], date, calendar)
                r = dict(rec)
                r["days_held"] = int(dh) if dh is not None else int(rec.get("days_held", 0))
                book_open[code] = r
                prices[code] = float(dv["close"])
                views[code] = dv
            if book_open:
                splan = call_production_close_plan(book_open, prices, date)
                for row in splan:
                    if row.get("reason") in ("horizon_expired", "sl5_deep"):
                        code = row["code"]
                        rec = positions.get(code)
                        if rec is None:
                            continue
                        dv = views[code]
                        if locked_limit_down_close(dv, dv["prev_close"], code,
                                                   (meta.get(code) or {}).get("name", "")):
                            fills.append({"seq": _next_seq(), "date": date, "code": code,
                                          "side": "SELL_BLOCKED",
                                          "reason": "limit_down_locked_close",
                                          "qty": rec["qty"], "price": None, "price_ref": None,
                                          "notional": 0.0, "fee": 0.0, "cash_after": cash,
                                          "position_qty_after": rec["qty"]})
                            continue
                        sell_position(rec, date, float(prices[code]),
                                      row.get("reason"), row.get("exit_leg"),
                                      "close_proxy(%s)" % dv.get("close_source"))
        # ── 日终权益 ──
        mv = 0.0
        missing_mark = 0
        missing_intraday = 0
        for code, rec in positions.items():
            dv = view.day_view(code, date)
            if not dv["has_1000"] and rec["entry_date"] < date:
                missing_intraday += 1
            px = dv["close"] if (dv["close"] and not dv.get("price_adjustment_mismatch")) \
                else rec.get("last_close")
            if px is None:
                missing_mark += 1
                px = rec["entry_fill_price"]
            rec["last_close"] = px
            mv += float(px) * int(rec["qty"])
        equity = cash + mv
        prev_eq = daily_rows[-1]["equity"] if daily_rows else initial_cash
        daily_ret_pct = (equity / prev_eq - 1.0) * 100.0 if prev_eq > 0 else None
        peak_equity = max(peak_equity, equity)
        dd_pct = (equity / peak_equity - 1.0) * 100.0 if peak_equity > 0 else None
        realized_cum = sum(t["pnl_yuan"] for t in closed_trades)
        unrealized_now = sum(
            float(r.get("last_close") or r["entry_fill_price"]) * int(r["qty"])
            - r["cost_gross"] - r["entry_fee"] for r in positions.values())
        fees_today = sum(f["fee"] for f in fills
                         if f["date"] == date and f["side"] in ("BUY", "SELL"))
        daily_rows.append({
            "date": date, "cash": cash, "market_value": mv, "equity": equity,
            "daily_return_pct": daily_ret_pct, "peak_equity": peak_equity,
            "drawdown_pct": dd_pct,
            "realized_pnl_cum_yuan": realized_cum,
            "unrealized_pnl_yuan": unrealized_now,
            "fees_today_yuan": fees_today,
            "n_positions": len(positions),
            "n_fills_buy": sum(1 for f in fills if f["date"] == date and f["side"] == "BUY"),
            "n_fills_sell": sum(1 for f in fills if f["date"] == date and f["side"] == "SELL"),
            "sell_blocked_events": sum(1 for f in fills if f["date"] == date
                                       and f["side"] == "SELL_BLOCKED"),
            "no_fill_today": sum(1 for nf in no_fill_rows if nf["date"] == date),
            "missing_marks": missing_mark,
            "missing_intraday_positions": missing_intraday,
            "data_status": ("ok" if (missing_mark == 0 and missing_intraday == 0)
                            else "degraded_missing_marks=%d,missing_10am=%d"
                            % (missing_mark, missing_intraday)),
        })

    for nf in no_fill_rows:
        nf["opportunity_cost_source"] = (
            "B0_baseline_resolved_net_ret_pct"
            if nf.get("opportunity_cost_ret_pct") is not None
            else "NA_no_resolved_B0_counterfactual")

    last_equity = daily_rows[-1]["equity"] if daily_rows else initial_cash
    realized_sum = sum(t["pnl_yuan"] for t in closed_trades)
    unrealized = 0.0
    open_rows = []
    for code, rec in positions.items():
        px = rec.get("last_close") or rec["entry_fill_price"]
        upnl = float(px) * int(rec["qty"]) - rec["cost_gross"] - rec["entry_fee"]
        unrealized += upnl
        open_rows.append({
            "code": code, "qty": int(rec["qty"]), "entry_date": rec["entry_date"],
            "entry_fill_price": rec["entry_fill_price"],
            "cost_gross": rec["cost_gross"], "entry_fee": rec["entry_fee"],
            "last_close": float(px), "market_value": float(px) * int(rec["qty"]),
            "unrealized_pnl_yuan": upnl,
            "unrealized_pct": (upnl / rec["cost_gross"] * 100.0
                               if rec["cost_gross"] > 0 else None),
            "board": rec.get("board", ""),
            "censored_reason": "open_at_end_mark_to_market_not_final",
        })
    actual_fills = [f for f in fills if f["side"] in ("BUY", "SELL")]
    recon_ok = abs((cash + sum(
        float(rec.get("last_close") or rec["entry_fill_price"]) * int(rec["qty"])
        for rec in positions.values())) - last_equity) < 1e-6
    pnl_identity_ok = abs((initial_cash + realized_sum + unrealized) - last_equity) < 1e-4
    eq_series = [r["equity"] for r in daily_rows]
    rets = [r["daily_return_pct"] for r in daily_rows if r.get("daily_return_pct") is not None]
    peak = 0.0
    max_dd = 0.0
    for e in eq_series:
        peak = max(peak, e)
        if peak > 0:
            max_dd = min(max_dd, e / peak - 1.0)
    daily_ci = _daily_return_ci(daily_rows, cfg)
    opp = [nf["opportunity_cost_ret_pct"] for nf in no_fill_rows
           if nf.get("opportunity_cost_ret_pct") is not None]
    total_fees = sum(f["fee"] for f in actual_fills)
    return {
        "config": {"initial_cash": initial_cash, "single_budget": single_budget,
                   "daily_budget": daily_budget, "cash_headroom": headroom,
                   "min_lot": min_lot, "slippage_bp_each_side": slippage_bp,
                   "fees": "core.cost_model + 5 yuan min commission",
                   "production_ready": False,
                   "allow_limit_up_fill_keys_count": len(allow_lu),
                   "note": "proxy portfolio replay: 10:00 close fills, 15:00 close for 14:50, missing intraday holds"},
        "fills": fills, "daily": daily_rows, "closed_trades": closed_trades,
        "open_positions": open_rows,
        "no_fill_rows": no_fill_rows,
        "summary": {
            "initial_cash": initial_cash, "final_cash": cash,
            "final_equity": last_equity,
            "total_return_pct": (last_equity / initial_cash - 1.0) * 100.0 if initial_cash else None,
            "max_drawdown_pct": max_dd * 100.0,
            "n_days": len(daily_rows),
            "n_fills": len(actual_fills),
            "n_fills_buy": sum(1 for f in actual_fills if f["side"] == "BUY"),
            "n_fills_sell": sum(1 for f in actual_fills if f["side"] == "SELL"),
            "n_sell_blocked_events": sum(1 for f in fills if f["side"] == "SELL_BLOCKED"),
            "n_closed_trades": len(closed_trades),
            "closed_mean_ret_pct": (statistics.mean([t["ret_net_pct"] for t in closed_trades
                                                     if t["ret_net_pct"] is not None])
                                    if any(t["ret_net_pct"] is not None for t in closed_trades) else None),
            "n_open_positions": len(positions),
            "no_fill_count": len(no_fill_rows),
            "no_fill_reason_counts": dict(Counter(nf["reason"] for nf in no_fill_rows)),
            "opportunity_cost_n": len(opp),
            "opportunity_cost_mean_counterfactual_ret_pct": statistics.mean(opp) if opp else None,
            "reconciliation_cash_plus_mv_equals_equity": bool(recon_ok),
            "reconciliation_initial_plus_pnl_equals_equity": bool(pnl_identity_ok),
            "realized_pnl_yuan": realized_sum,
            "unrealized_pnl_yuan": unrealized,
            "total_fees_yuan": total_fees,
            "daily_return_mean_pct": statistics.mean(rets) if rets else None,
            "daily_return_std_pct": statistics.stdev(rets) if len(rets) > 1 else None,
            "daily_return_ci95": daily_ci,
            "daily_return_ci95_low": (daily_ci or [None, None])[0],
            "daily_return_ci95_high": (daily_ci or [None, None])[1],
            "capacity_note": "max simultaneous positions=%d; budget cap single=%.0f daily=%.0f" % (
                max((r["n_positions"] for r in daily_rows), default=0), single_budget, daily_budget),
        },
    }


def build_portfolio_audit(portfolio: dict, cfg: dict, calendar: list) -> dict:
    """FIX1/F5：由组合原始明细重建汇总并对账（每条对账均可由落盘 CSV 重算）。"""
    daily = portfolio.get("daily") or []
    fills = portfolio.get("fills") or []
    actual_fills = [f for f in fills if f.get("side") in ("BUY", "SELL")]
    closed = portfolio.get("closed_trades") or []
    no_fill = portfolio.get("no_fill_rows") or []
    open_rows = portfolio.get("open_positions") or []
    summary = portfolio.get("summary") or {}

    def _chk(name, observed, expected, tol=1e-6, note=""):
        ok = False
        diff = None
        try:
            diff = float(observed) - float(expected)
            ok = abs(diff) <= tol
        except (TypeError, ValueError):
            ok = observed == expected
        return {"scope": "portfolio_simulation", "check": name,
                "status": "reconciled" if ok else "UNRECONCILED",
                "observed": observed, "expected": expected, "difference": diff, "note": note}

    rows = []
    # 1) 每日 cash+mv=equity & 现金非负
    bad_daily = [r["date"] for r in daily
                 if abs(float(r["cash"]) + float(r["market_value"]) - float(r["equity"])) > 1e-6]
    rows.append(_chk("portfolio_daily_cash_plus_mv_equals_equity", len(bad_daily), 0,
                     tol=0, note="bad dates=%s" % bad_daily[:5]))
    neg_cash = [r["date"] for r in daily if float(r["cash"]) < -1e-6]
    rows.append(_chk("portfolio_cash_non_negative_all_days", len(neg_cash), 0, tol=0,
                     note="negative dates=%s" % neg_cash[:5]))
    # 2) 现金流水重放
    replay_cash = float(cfg.get("portfolio_initial_cash", 500000.0))
    cash_ok = True
    for f in sorted(actual_fills, key=lambda x: int(x.get("seq") or 0)):
        if f["side"] == "BUY":
            replay_cash -= float(f["notional"]) + float(f["fee"])
        else:
            replay_cash += float(f["notional"]) - float(f["fee"])
        if abs(replay_cash - float(f.get("cash_after", replay_cash))) > 1e-6:
            cash_ok = False
    rows.append(_chk("portfolio_cash_flow_replay_matches_fills", replay_cash,
                     float(summary.get("final_cash", replay_cash)), tol=1e-6,
                     note="cash_ok=%s" % cash_ok))
    rows.append(_chk("portfolio_fill_cash_after_consistent", 1 if cash_ok else 0, 1, tol=0))
    # 3) 初始现金 + 已实现 + 未实现 = 期末权益
    realized = sum(float(t["pnl_yuan"]) for t in closed)
    unrealized = sum(float(r["unrealized_pnl_yuan"]) for r in open_rows)
    final_eq = float(daily[-1]["equity"]) if daily else float(cfg.get("portfolio_initial_cash", 500000.0))
    rows.append(_chk("portfolio_initial_plus_realized_unrealized_equals_final_equity",
                     float(cfg.get("portfolio_initial_cash", 500000.0)) + realized + unrealized,
                     final_eq, tol=1e-4))
    rows.append(_chk("portfolio_realized_pnl_matches_summary", realized,
                     float(summary.get("realized_pnl_yuan", 0.0)), tol=1e-4))
    rows.append(_chk("portfolio_unrealized_pnl_matches_summary", unrealized,
                     float(summary.get("unrealized_pnl_yuan", 0.0)), tol=1e-4))
    # 4) 最大回撤由 daily 重算
    peak = 0.0; mdd = 0.0
    for r in daily:
        e = float(r["equity"]); peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1.0)
    rows.append(_chk("portfolio_max_drawdown_recomputed_pct", mdd * 100.0,
                     float(summary.get("max_drawdown_pct", 0.0)), tol=1e-9))
    # 5) 明细计数一致
    rows.append(_chk("portfolio_closed_count_matches_detail", len(closed),
                     int(summary.get("n_closed_trades", -1)), tol=0))
    rows.append(_chk("portfolio_no_fill_count_matches_detail", len(no_fill),
                     int(summary.get("no_fill_count", -1)), tol=0))
    rows.append(_chk("portfolio_open_count_matches_detail", len(open_rows),
                     int(summary.get("n_open_positions", -1)), tol=0))
    rows.append(_chk("portfolio_fills_count_matches_detail", len(actual_fills),
                     int(summary.get("n_fills", -1)), tol=0))
    # 6) 整手 / 最低佣金 / T+1 / 不加仓 / 费用重算
    bad_lot = [f for f in actual_fills if int(f["qty"]) % int(cfg.get("min_lot", 100)) != 0]
    rows.append(_chk("portfolio_lot_100_all_fills", len(bad_lot), 0, tol=0))
    bad_fee = [f for f in actual_fills
               if abs(fee_yuan(float(f["notional"]), f["side"]) - float(f["fee"])) > 1e-6]
    rows.append(_chk("portfolio_min_commission_fee_recompute", len(bad_fee), 0, tol=0))
    bad_t1 = [t for t in closed if str(t["exit_date"]) <= str(t["entry_date"])]
    rows.append(_chk("portfolio_t1_exit_after_entry", len(bad_t1), 0, tol=0))
    held = {}
    pyr = 0
    for f in sorted(actual_fills, key=lambda x: int(x.get("seq") or 0)):
        if f["side"] == "BUY":
            if held.get(f["code"], 0) > 0:
                pyr += 1
            held[f["code"]] = held.get(f["code"], 0) + int(f["qty"])
        else:
            held[f["code"]] = max(0, held.get(f["code"], 0) - int(f["qty"]))
    rows.append(_chk("portfolio_no_pyramiding_constraint", pyr, 0, tol=0))
    return {
        "rows": rows,
        "all_reconciled": all(r["status"] == "reconciled" for r in rows),
        "closed_trades": closed, "no_fill_rows": no_fill,
        "open_rows": open_rows,
        "daily_rows": daily,
        "fills_rows": actual_fills,
        "summary": summary,
    }


def build_execution_sensitivity(bundle: dict, cfg: dict, view: MarketView,
                                selection: dict, trades: list,
                                portfolio_s0: dict) -> list:
    """FIX1/F6.1：涨停代理 no_fill 敏感性 S0（保守主口径） vs S1（121 笔 low<high=close 假设可成交）。"""
    def _entry_filled(rows):
        return sum(1 for t in rows if t.get("status") != NO_FILL)

    def _row(scenario, desc, rows, port):
        resolved = [t for t in rows if t.get("status") == RESOLVED and t.get("ret_net_pct") is not None]
        st = estimand_block(resolved, cfg, "ret_net_pct", "resolved_only:" + scenario)
        tw = st.get("trade_weighted") or {}
        dw = st.get("daily_equal_weight") or {}
        ps = port.get("summary") or {}
        funnel = Counter(t.get("status") for t in rows)
        return {
            "scenario": scenario, "description": desc,
            "n_selected": len(rows),
            "n_entry_filled_estimate": _entry_filled(rows),
            "n_no_fill": funnel.get(NO_FILL, 0),
            "n_resolved": funnel.get(RESOLVED, 0),
            "n_missing_data": funnel.get(MISSING_DATA, 0),
            "n_open_censored": funnel.get(OPEN_CENSORED, 0),
            "resolved_share_pct": (funnel.get(RESOLVED, 0) / len(rows) * 100.0) if rows else None,
            "trade_weighted_mean_net_pct": tw.get("mean_pct"),
            "trade_weighted_ci95_low": (tw.get("ci95") or [None, None])[0],
            "trade_weighted_ci95_high": (tw.get("ci95") or [None, None])[1],
            "daily_equal_mean_net_pct": dw.get("mean_pct"),
            "daily_equal_ci95_low": (dw.get("ci95") or [None, None])[0],
            "daily_equal_ci95_high": (dw.get("ci95") or [None, None])[1],
            "portfolio_total_return_pct": ps.get("total_return_pct"),
            "portfolio_max_drawdown_pct": ps.get("max_drawdown_pct"),
            "portfolio_n_closed_trades": ps.get("n_closed_trades"),
            "portfolio_no_fill_count": ps.get("no_fill_count"),
        }

    s0_row = _row("S0", "conservative proxy: 10:00 close at limit-up & high=close => no_fill (main rule)",
                  trades, portfolio_s0)
    s1_trades = [dict(t) for t in trades]
    flipped = set()
    n_one_price = 0
    for i, t in enumerate(s1_trades):
        if t.get("status") != NO_FILL:
            continue
        low = t.get("low"); high = t.get("high")
        close = t.get("close") if t.get("close") is not None else t.get("entry")
        if low is None or high is None or close is None:
            continue
        if abs(float(high) - float(close)) > 1e-9:
            continue
        if abs(float(low) - float(high)) <= 1e-9:
            n_one_price += 1   # 一字板仍 no_fill
            continue
        # low < high == close == limit-up：S1 假设可按 10:00 收盘价 + 既定成本成交，保留真实退出/费用/删失
        base = dict(t)
        base["entry"] = float(close)
        sim = simulate_exit(base, view, cfg)
        row = dict(t)
        row.update({"status": sim["status"], "exit_date": sim["exit_date"],
                    "exit_price": sim["exit_price"], "exit_reason": sim["exit_reason"],
                    "exit_leg": sim["exit_leg"], "held_days": sim["held_days"],
                    "halt_days": sim["halt_days"], "missing_reason": sim["missing_reason"],
                    "missing_date": sim["missing_date"]})
        if sim["status"] == RESOLVED:
            ex = float(sim["exit_price"])
            row["gross_ret_pct"] = (ex / float(close) - 1.0) * 100.0
            row["ret_net_pct"] = net_return_pct(float(close), ex, "stock")
        else:
            row["gross_ret_pct"] = None
            row["ret_net_pct"] = None
        row["s1_assumed_fill"] = True
        s1_trades[i] = row
        flipped.add((t["date"], t["code"]))
    portfolio_s1 = run_portfolio_replay(bundle, cfg, view, selection, s1_trades,
                                        allow_limit_up_fill_keys=flipped)
    s1_row = _row("S1", "optimistic hypothetical: %d low<high=close limit-up picks assumed fillable at "
                  "10:00 close + same fees; %d one-price (low=high=close) still no_fill"
                  % (len(flipped), n_one_price), s1_trades, portfolio_s1)
    s1_row["n_one_price_still_no_fill"] = n_one_price
    s1_row["n_flipped_from_no_fill"] = len(flipped)
    s1_row["delta_trade_weighted_mean_pct_vs_S0"] = (
        (s1_row["trade_weighted_mean_net_pct"] - s0_row["trade_weighted_mean_net_pct"])
        if (s1_row["trade_weighted_mean_net_pct"] is not None
            and s0_row["trade_weighted_mean_net_pct"] is not None) else None)
    s1_row["delta_portfolio_total_return_pct_vs_S0"] = (
        (s1_row["portfolio_total_return_pct"] - s0_row["portfolio_total_return_pct"])
        if (s1_row["portfolio_total_return_pct"] is not None
            and s0_row["portfolio_total_return_pct"] is not None) else None)
    _nf = [t for t in trades if t.get("status") == NO_FILL]
    _one_price_total = sum(1 for t in _nf
                           if t.get("low") is not None and t.get("high") is not None
                           and abs(float(t["low"]) - float(t["high"])) <= 1e-9)
    _low_lt_high_total = sum(1 for t in _nf
                             if t.get("low") is not None and t.get("high") is not None
                             and float(t["low"]) < float(t["high"]) - 1e-9)
    s0_row["n_one_price_low_high_close"] = _one_price_total
    s0_row["n_low_lt_high_close"] = _low_lt_high_total
    s0_row["note"] = ("主口径：涨停 no_fill 是保守代理规则（high=close=涨停价），不是盘口排队事实；"
                      "其中 low=high=close %d 笔、low<high=close %d 笔。S1 仅为假设边界，不是真实可成交。"
                      % (_one_price_total, _low_lt_high_total))
    s1_row["note"] = s0_row["note"]
    return [s0_row, s1_row], {"s1_trades": s1_trades, "flipped_keys": sorted(flipped),
                               "portfolio_s1": portfolio_s1}


# ═════════════════════════════ OOS / 恢复门槛 ═════════════════════════════

def _pool_split_stats(rows: list, cfg: dict) -> dict:
    """按 pool_source 分层：selected/resolved/no_fill/missing + 均值与匹配 CI（FIX1/F6.2）。"""
    out = {}
    for src in sorted({str(r.get("pool_source") or "unknown") for r in rows}):
        sub = [r for r in rows if str(r.get("pool_source") or "unknown") == src]
        res = [r for r in sub if r.get("status") == RESOLVED and r.get("ret_net_pct") is not None]
        st = estimand_block(res, cfg, "ret_net_pct", "resolved_only:pool_source=" + src)
        tw = st.get("trade_weighted") or {}
        dw = st.get("daily_equal_weight") or {}
        out[src] = {
            "selected": len(sub),
            "resolved": len(res),
            "open_censored": sum(1 for r in sub if r.get("status") == OPEN_CENSORED),
            "missing_data": sum(1 for r in sub if r.get("status") == MISSING_DATA),
            "no_fill": sum(1 for r in sub if r.get("status") == NO_FILL),
            "trade_weighted_n": tw.get("n"), "trade_weighted_n_dates": tw.get("n_dates"),
            "trade_weighted_mean_net_pct": tw.get("mean_pct"),
            "trade_weighted_ci95": tw.get("ci95"),
            "trade_weighted_median_pct": tw.get("median_pct"),
            "trade_weighted_win_rate_pct": tw.get("win_rate_pct"),
            "daily_equal_mean_net_pct": dw.get("mean_pct"),
            "daily_equal_ci95": dw.get("ci95"),
        }
    return out


def build_oos_results(trades: list, cfg: dict, stats: dict | None = None) -> dict:
    blocks = cfg.get("oos_blocks") or []
    out_blocks = []
    sufficient = True
    for name, start, end in blocks:
        rows = [t for t in trades if str(start) <= str(t["date"]) <= str(end)]
        resolved = [t for t in rows if t["status"] == RESOLVED and t.get("ret_net_pct") is not None]
        st = estimand_block(resolved, cfg, "ret_net_pct", "resolved_only:" + name)
        tw = st.get("trade_weighted") or {}
        dw = st.get("daily_equal_weight") or {}
        n_res = len(resolved)
        if n_res == 0:
            sufficient = False
        out_blocks.append({
            "block": name, "start": start, "end": end,
            "selected": len(rows), "resolved": n_res,
            "open_censored": sum(1 for t in rows if t["status"] == OPEN_CENSORED),
            "missing_data": sum(1 for t in rows if t["status"] == MISSING_DATA),
            "no_fill": sum(1 for t in rows if t["status"] == NO_FILL),
            "n_dates": tw.get("n_dates"),
            "trade_weighted_mean_net_pct": tw.get("mean_pct"),
            "trade_weighted_ci95": tw.get("ci95"),
            "daily_equal_mean_net_pct": dw.get("mean_pct"),
            "daily_equal_ci95": dw.get("ci95"),
            "by_pool_source": _pool_split_stats(rows, cfg),
            "mean_components_b4": None,
        })
    status = "OOS_DESCRIPTIVE_COMPLETE" if sufficient else "BLOCKED_DATA"
    return {
        "research_id": "OSC-PIT-REBUILD-1",
        "method": ("descriptive chronological fixed blocks; no random shuffle; no parameter selection/training "
                   "performed in this rebuild; NOT confirmatory out-of-sample"),
        "data_source": "full-sample B0 trades partitioned by entry date; descriptive only",
        "blocks": out_blocks,
        "by_pool_source_full_sample": _pool_split_stats(trades, cfg),
        "status": status,
        "confirmatory_oos_claim": False,
        "confirmatory_oos_available": False,
        "reason": ("historical window is a single market phase; block-level n is small; "
                   "no rule was selected/trained here so formal walk-forward confirmation is not claimed; "
                   "full-sample B0 is descriptive only and must not be used as OOS observation"),
        "walk_forward_rule_selection_performed": False,
        "insufficient_data_note": "若未来需要 confirmatory OOS，须冻结候选规则后以时间顺序 train/validation/test 重新预注册",
    }


def evaluate_natural_forward_sufficiency(bundle: dict, version: dict, cfg: dict) -> dict:
    positions = (bundle or {}).get("positions") or {}
    closed = positions.get("closed") or {}
    current_rows = []
    for code, rec in closed.items():
        if not isinstance(rec, dict):
            continue
        ed = str(rec.get("entry_date") or "")
        if ed and ledger_version_of(ed).startswith("tcombo_pop05"):
            current_rows.append(rec)
    with_price = []
    for rec in current_rows:
        try:
            ep = float(rec.get("entry_price")); xp = float(rec.get("exit_price"))
        except (TypeError, ValueError):
            continue
        if ep > 0 and xp > 0:
            with_price.append(rec)
    entry_days = sorted({str(r.get("entry_date")) for r in current_rows if r.get("entry_date")})
    identity_ok = True
    for r in current_rows:
        ed = str(r.get("entry_date") or "")
        xd = str(r.get("exit_date") or "")
        if ed < "2026-12-20" or (xd and xd < ed):
            identity_ok = False
    min_closed = int(cfg.get("natural_forward_min_closed_trades", 50))
    min_days = int(cfg.get("natural_forward_min_entry_days", 30))
    passed = bool(len(with_price) >= min_closed and len(entry_days) >= min_days
                  and identity_ok and version is not None)
    return {
        "passed": passed,
        "observed": {
            "current_version": "tcombo_pop05(>=2026-12-20)",
            "current_version_closed_records": len(current_rows),
            "current_version_closed_with_price": len(with_price),
            "current_version_distinct_entry_days": len(entry_days),
            "ledger_records_total": len(closed),
            "rule_identity_consistent": bool(identity_ok),
            "version_comparability_present": version is not None,
        },
        "thresholds": {"min_closed_with_price": min_closed,
                       "min_distinct_entry_days": min_days,
                       "note": "30日/50笔仅为最低留痕，非统计晋级充分条件"},
        "source": "bundle.positions.closed (production ledger, read-only) + ledger_version_of(entry_date)",
    }


def evaluate_recovery_gate(trades: list, stats: dict, portfolio: dict,
                           oos: dict, cfg: dict, bundle: dict | None = None,
                           version: dict | None = None) -> dict:
    """FIX1/F3：所有条件均由实际数据计算；OOS 条件在无 confirmatory OOS 时 NA/FAIL；
    永不在本任务自动授权生产或 canary。"""
    tw = stats.get("trade_weighted") or {}
    dw = stats.get("daily_equal_weight") or {}
    ps = (portfolio or {}).get("summary") or {}
    eg = stats.get("execution_grade") or {}
    thr = float(cfg.get("economic_threshold_net_pct", 0.20))
    conds = []
    # 1) OOS 条件：没有 confirmatory OOS 时必须 NA + false，不得用全样本 B0 冒充
    oos_available = bool(oos.get("confirmatory_oos_available", False))
    if not oos_available:
        conds.append({
            "condition": "oos_net_mean_above_frozen_threshold",
            "passed": False,
            "observed": None,
            "na_reason": "confirmatory_oos_not_available",
            "threshold_net_pct": thr,
            "descriptive_full_sample_only": {
                "label": "descriptive_not_oos",
                "trade_weighted_mean_net_pct": tw.get("mean_pct"),
                "daily_equal_mean_net_pct": dw.get("mean_pct"),
                "note": "full-sample B0 is descriptive only and NOT used as OOS observation",
            },
            "source": "oos_results.confirmatory_oos_available == False",
        })
    else:
        obs = oos.get("confirmatory_oos_metrics") or {}
        obs_tw = obs.get("trade_weighted_mean_net_pct")
        obs_dw = obs.get("daily_equal_mean_net_pct")
        conds.append({
            "condition": "oos_net_mean_above_frozen_threshold",
            "passed": bool(obs_tw is not None and obs_dw is not None
                           and obs_tw >= thr and obs_dw >= thr),
            "observed": {"trade_weighted_mean_net_pct": obs_tw,
                         "daily_equal_mean_net_pct": obs_dw},
            "na_reason": None, "threshold_net_pct": thr,
            "source": "oos_results.confirmatory_oos_metrics",
        })
    # 2) 组合 estimand CI 判定：逐笔/日等权/事件组合日收益三者下界都 >0 才通过
    tw_low = (tw.get("ci95") or [None, None])[0]
    dw_low = (dw.get("ci95") or [None, None])[0]
    port_ci = ps.get("daily_return_ci95") or [None, None]
    port_low = port_ci[0] if isinstance(port_ci, (list, tuple)) and port_ci else None
    port_obs = {
        "trade_weighted_ci95_low": tw_low,
        "daily_equal_ci95_low": dw_low,
        "portfolio_daily_return_ci95_low": port_low,
        "portfolio_daily_ci_method": "date_cluster_bootstrap_daily_returns",
        "portfolio_n_days": ps.get("n_days"),
    }
    conds.append({
        "condition": "portfolio_estimand_ci95_lower_gt_zero",
        "passed": bool(tw_low is not None and tw_low > 0
                       and dw_low is not None and dw_low > 0
                       and port_low is not None and port_low > 0),
        "observed": port_obs,
        "requirements": ["trade_weighted_ci95_low > 0", "daily_equal_ci95_low > 0",
                         "portfolio_daily_return_ci95_low > 0 (event portfolio estimand)"],
        "source": "stats trade_weighted/daily_equal CI + portfolio.summary.daily_return_ci95",
    })
    # 3) 时间块稳定性（描述性块，非 confirmatory OOS；必须所有块下界>0）
    blocks = oos.get("blocks") or []
    block_rows = []
    for b in blocks:
        lo = (b.get("trade_weighted_ci95") or [None, None])[0]
        block_rows.append({"block": b.get("block"), "trade_weighted_ci95_low": lo,
                           "trade_weighted_mean_net_pct": b.get("trade_weighted_mean_net_pct"),
                           "n_resolved": b.get("resolved"),
                           "by_pool_source": list((b.get("by_pool_source") or {}).keys())})
    block_pass = bool(blocks) and all(
        r["trade_weighted_ci95_low"] is not None and r["trade_weighted_ci95_low"] > 0
        for r in block_rows)
    conds.append({
        "condition": "stability_across_time_blocks",
        "passed": block_pass,
        "observed": {"blocks": block_rows, "n_blocks": len(blocks),
                     "blocks_ci_lower_positive": block_pass},
        "note": "descriptive blocks only; also requires per-pool_source disclosure",
        "source": "oos_results.blocks",
    })
    # 4) 自然前向同版本样本（实算，不硬编码）
    nf = evaluate_natural_forward_sufficiency(bundle or {}, version, cfg)
    conds.append({
        "condition": "natural_forward_same_version_sufficient",
        "passed": bool(nf["passed"]),
        "observed": nf["observed"], "thresholds": nf["thresholds"],
        "source": nf["source"],
    })
    # 5) 数据完整性与 Manifest（实算 proxy 比例/VWAP/1min 覆盖/Manifest）
    n_pg = int(eg.get("n_production_grade", 0) or 0)
    n_proxy = int(eg.get("n_proxy_replay", 0) or 0)
    n_tot = n_pg + n_proxy
    proxy_ratio = (n_proxy / n_tot) if n_tot else None
    vwap_ratio = eg.get("vwap_exact_ratio")
    min1_ratio = eg.get("minute_path_1min_ratio")
    manifest_complete = bool(eg.get("manifest_complete", False))
    conds.append({
        "condition": "data_completeness_and_manifest",
        "passed": bool(n_tot > 0 and proxy_ratio == 0.0 and vwap_ratio == 1.0
                       and min1_ratio == 1.0 and manifest_complete),
        "observed": {
            "n_selected": n_tot, "n_production_grade": n_pg, "n_proxy_replay": n_proxy,
            "proxy_ratio": proxy_ratio, "vwap_exact_ratio": vwap_ratio,
            "minute_path_1min_ratio": min1_ratio, "manifest_complete": manifest_complete,
            "note": "price_pit_pass=true 不等于 universe_pit_pass=true；proxy 不得升级 production-grade",
        },
        "source": "stats.execution_grade + bundle.manifest_complete",
    })
    # 6) 版本混用（读实际版本对账）
    vm = version or {}
    vm_rows = vm.get("rows") or []
    unversioned = int(vm.get("unversioned_closed", 0) or 0)
    vm_pass = bool(version is not None and vm.get("all_versions_combinable") is False
                   and unversioned == 0)
    conds.append({
        "condition": "no_unexplained_version_mixing",
        "passed": vm_pass,
        "observed": {
            "all_versions_combinable": vm.get("all_versions_combinable"),
            "unversioned_closed": unversioned,
            "version_row_count": len(vm_rows),
            "versions": [r.get("version") for r in vm_rows],
        },
        "source": "version_comparability (positions ledger entry_date rule boundaries)",
    })
    all_passed = all(bool(c.get("passed")) for c in conds)
    return {
        "recovery_eligible": bool(all_passed),
        "all_conditions_passed": bool(all_passed),
        "production_change_authorized": False,
        "canary_not_authorized": True,
        "production_ready": False,
        "eligibility_note": ("recovery_eligible=true 仅表示可提交 owner 审核，不构成生产恢复或 canary 授权；"
                             "本任务在任何结果下都输出 production_change_authorized=false / "
                             "canary_not_authorized=true / production_ready=false"),
        "conditions": conds,
        "review_submission_allowed_only": bool(all_passed),
    }


# ═════════════════════════════ 旧样本差异解释 ═════════════════════════════

def reconcile_legacy_e1(e1_rows: list, bundle: dict, view: MarketView) -> dict:
    """解释原报告 437 vs 独立复算 436 vs 新 PIT 管线的样本差异。"""
    n = len(e1_rows)
    exact_1000 = 0
    gap_not_held = 0
    open_gap_gt8 = 0
    missing_bar = 0
    both_exit_resolved = 0
    for r in e1_rows:
        code = str(r.get("code") or "").zfill(6)
        day = r.get("date")
        dv = view.day_view(code, day)
        if not dv["traded"] or not dv["has_1000"]:
            missing_bar += 1
        else:
            exact_1000 += 1
            try:
                pc = float(r.get("entry")) / (1.0 + float(r.get("gap10")))
                if dv["l1000"] < pc:
                    gap_not_held += 1
                if dv["open"] is not None and pc > 0 and (dv["open"] / pc - 1.0) > 0.08:
                    open_gap_gt8 += 1
            except (TypeError, ValueError, ZeroDivisionError):
                pass
        if r.get("ret_net") not in (None, "") and r.get("legacy_ret") not in (None, ""):
            both_exit_resolved += 1
    return {
        "old_report_n_D": 437,
        "independent_n_D": 436,
        "e1_trades_csv_rows": n,
        "rows_with_both_current_and_legacy_exit_resolved": both_exit_resolved,
        "rows_with_exact_1000_bar": exact_1000,
        "rows_missing_exact_1000_bar": missing_bar,
        "rows_gap_not_held_at_1000_low_lt_prev_close": gap_not_held,
        "rows_open_gap_gt_8pct": open_gap_gt8,
        "explanation": (
            "旧 437 来源：e1_trades.csv 444 行中 437 行 current/legacy 两套卖侧都闭合；"
            "独立复算 436 来自更严格的逐棒复算（1 行缺精确 10:00 棒被剔除），统计口径一致。"
            "新管线样本按生产 decision.evaluate（要求 low>=prev_close、close>prev_close、close>VWAP）、"
            "G8 开盘 gap 上限、MIN_POOL、as-of 昨收新鲜度、top4 先冻结后算退出重建，"
            "并在缺 VWAP 时显式 proxy_replay；且删除了旧 E1 以 D 收盘筛选与未来闭合状态影响 top4 的缺陷，"
            "因此 n 与旧 437/436 不同是方法差异而非数值硬编码。"),
    }


# ═════════════════════════════ 合成数据（测试夹具） ═════════════════════════════

def _weekdays(start: str, end: str) -> list:
    from datetime import date, timedelta
    cur = date.fromisoformat(start)
    e = date.fromisoformat(end)
    out = []
    while cur <= e:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def synthetic_bundle(cfg: dict | None = None) -> dict:
    """确定性合成 PIT 数据集：4 个 pick（2 resolved / 1 open_censored / 1 missing_data）。"""
    cfg = cfg or {}
    cal = _weekdays("2026-05-01", "2026-07-31")
    d_idx = cal.index("2026-07-20")
    d0 = cal[d_idx]
    codes = ["600001", "600002", "600003", "600004"]
    boards = {c: "测试板" for c in codes}
    meta = {c: {"name": "合成%s" % c[-1]} for c in codes}
    daily = {c: [] for c in codes}

    def daily_row(day, o, h, l, c, v=100000.0):
        return (day, o, h, l, c, v)

    # 历史：全部 11.0；D-2 起构造弱票（prev_close<MA20）
    for ci, code in enumerate(codes):
        for i, day in enumerate(cal):
            if i <= d_idx - 3:
                px = 11.0
                daily[code].append(daily_row(day, px, px, px, px))
            elif i == d_idx - 2:
                px = [8.80, 10.00, 10.00, 10.00][ci]
                daily[code].append(daily_row(day, px, px, px, px))
            elif i == d_idx - 1:
                # S1 +10%；S2/S3/S4 构造弱且不同缺口
                px = [9.68, 10.60, 10.20, 10.35][ci]
                daily[code].append(daily_row(day, px, px, px, px))
            elif i == d_idx:
                # D 日：10:00 闭合价（决定 gap），日线收盘与 30min 15:00 一致
                entry = [10.00, 10.93, 10.45, 10.66][ci]
                daily[code].append(daily_row(day, entry * 0.99, entry * 1.01, entry * 0.985, entry))
            else:
                # D+1 起（停牌/无数据按票处理）
                step = i - d_idx
                if code == "600001":  # pop refund at D+1 morning
                    entry = 10.00
                    if step == 1:
                        c = entry * 1.01
                        daily[code].append(daily_row(day, entry * 0.995, c * 1.005, entry * 0.99, c))
                    else:
                        c = entry * 1.02
                        daily[code].append(daily_row(day, c * 0.99, c * 1.01, c * 0.98, c))
                elif code == "600002":  # weak universal -3% stop at D+1 close
                    entry = 10.93
                    if step == 1:
                        c = entry * 0.94
                        daily[code].append(daily_row(day, entry * 0.99, entry * 1.0, c * 0.99, c))
                    else:
                        c = entry * 0.95
                        daily[code].append(daily_row(day, c, c * 1.01, c * 0.99, c))
                elif code == "600003":  # open_censored: data ends after D+1, no exit trigger
                    entry = 10.45
                    if step == 1:
                        c = entry * 0.99
                        daily[code].append(daily_row(day, entry * 0.990, entry * 0.993, c * 0.995, c))
                    # step >=2: no daily row -> halted → open_censored at end
                else:  # 600004: daily continues, minute ends at D -> missing_data on D+1
                    entry = 10.66
                    c = entry * 1.0
                    daily[code].append(daily_row(day, c, c * 1.01, c * 0.99, c))
        # ensure daily has rows for all dates up to D (some rows may be missing for codes? handled above)

    # 30min minutes
    mins30 = {}
    mins5 = {}
    for ci, code in enumerate(codes):
        entry = [10.00, 10.93, 10.45, 10.66][ci]
        prev_close = [9.68, 10.60, 10.20, 10.35][ci]
        days = {}
        # D 日 10:00 bar 让 gap 排序：S1(3.31%) > S4(3.0%) > S3(2.45%) > S2(3.11%)?
        # 直接指定 10:00 close 为 entry，open=prev_close*1.002，low>=prev_close
        prev_day = cal[d_idx - 1]
        days[prev_day] = [
            ("09:30", prev_close, prev_close, prev_close, prev_close, 100.0),
            ("10:00", prev_close, prev_close, prev_close, prev_close, 1000.0),
            ("15:00", prev_close, prev_close, prev_close, prev_close, 1000.0)]
        for i, day in enumerate(cal):
            if day < d0:
                continue
            if day == d0:
                op = prev_close * 1.002
                lo = prev_close * 1.001
                hi = entry * 1.005
                cl = entry
                bars = [("09:30", op, op, lo, op, 1000.0),
                        ("10:00", op, hi, lo, cl, 50000.0)]
                # 其余 30min 棒
                rest_times = ["10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00"]
                last_c = cl
                for t in rest_times:
                    bars.append((t, last_c, last_c * 1.001, last_c * 0.999, last_c, 2000.0))
                days[day] = bars
                continue
            # forward days from daily row
            drow = next((r for r in daily[code] if r[0] == day), None)
            if code == "600004" and day > d0:
                continue  # minute ends at D → missing_data on D+1
            if not drow:
                continue
            o, h, l, c = drow[1], drow[2], drow[3], drow[4]
            bars = [("09:30", o, o, o, o, 1000.0)]
            if code == "600001" and day == cal[d_idx + 1]:
                # D+1 morning high >= entry*0.995 (pop target -0.5%), 10:00 close = entry*1.01
                h10 = entry * 1.012
                c10 = entry * 1.01
                bars.append(("10:00", o, h10, min(o, l), c10, 40000.0))
                rem = [("10:30", c10, c10, c10, c10, 1000.0), ("11:00", c10, c10, c10, c10, 1000.0),
                       ("11:30", c10, c10, c10, c10, 1000.0), ("13:30", c10, c10, c10, c10, 1000.0),
                       ("14:00", c10, c10, c10, c10, 1000.0), ("14:30", c10, c10, c10, c10, 1000.0),
                       ("15:00", c, c, c, c, 1000.0)]
                bars.extend(rem)
            else:
                # generic: 10:00 high below pop target for weak (entry*0.94), close = c
                h10 = max(o, l) * 1.001
                if code == "600002" and day == cal[d_idx + 1]:
                    h10 = entry * 0.990
                    c10 = entry * 0.98
                elif code == "600003" and day == cal[d_idx + 1]:
                    h10 = entry * 0.985
                    c10 = o * 0.995
                else:
                    h10 = max(o, c) * 1.0005
                    c10 = o
                bars.append(("10:00", o, h10, min(o, l), c10, 30000.0))
                rem_times = ["10:30", "11:00", "11:30", "13:30", "14:00", "14:30"]
                for t in rem_times:
                    bars.append((t, c10, c10, c10, c10, 1000.0))
                bars.append(("15:00", c, h, l, c, 2000.0))
            days[day] = bars
        mins30[code] = days

    sent_ma = {}
    for i, day in enumerate(cal):
        sent_ma[day] = 30.0 if i >= d_idx - 5 else 30.0  # weak <=40 → 3d / -3% universal / pop -0.5%
    bundle = {
        "root": ".",
        "calendar": cal,
        "daily": daily,
        "boards": boards,
        "meta": meta,
        "mins30": mins30,
        "mins5": mins5,
        "snapshots": {},
        "snapshot_meta": {},
        "sent_ma": sent_ma,
        "positions": {"open": {}, "closed": {}},
        "equity_daily_latest": {},
        "equity_daily_first": {},
        "attribution_summary": {},
        "input_records": [],
        "code_files": [],
        "git_identity": {"commit": "synthetic", "dirty": False, "status_porcelain": []},
        "protected_files": [],
        "synthetic": True,
    }
    return bundle


# ═════════════════════════════ 产物写盘 / run_rebuild ═════════════════════════════

def _write_csv(path: Path, rows: list, fields: list | None = None):
    if fields is None:
        fields = []
        seen = set()
        for r in rows:
            for k in r:
                if k not in seen:
                    seen.add(k)
                    fields.append(k)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fields})


def _write_json(path: Path, obj):
    with path.open("w", encoding="utf-8") as f:
        json.dump(json_safe(obj), f, ensure_ascii=False, indent=2, allow_nan=False)


def _core_payload(selection, trades, stats, arms, portfolio, oos, returns_rows,
                  version_rows, recon, prereg_hash, config) -> dict:
    """确定性核心负载（不含时间戳/run_id/路径）。"""
    sel_core = [[r["date"], r["code"], r["status"], r["reason"], r.get("selection_rank"),
                 round(float(r["gap10"]), 10) if r.get("gap10") is not None else None,
                 r.get("freeze_digest")] for r in selection["logs"]]
    tr_core = [[t["date"], t["code"], t["status"], t["exit_date"],
                round(float(t["exit_price"]), 6) if t.get("exit_price") is not None else None,
                round(float(t["ret_net_pct"]), 8) if t.get("ret_net_pct") is not None else None,
                t.get("exit_reason"), t.get("freeze_digest")] for t in trades]
    arm_core = {k: {kk: vv for kk, vv in v.items() if kk not in ("match_failed_details",)}
                for k, v in arms.get("arm_rows", {}).items()}
    port_s = portfolio.get("summary") or {}
    return {
        "config_hash": deterministic_digest(config),
        "preregistration_sha256": prereg_hash,
        "selection_rows": sel_core,
        "trades_rows": tr_core,
        "statistics": stats,
        "arms": arm_core,
        "returns_by_period": [[r["date"], r["code"], round(float(r["gross_ret_pct"]), 8),
                               round(float(r["net_ret_pct"]), 8), r["reconciled"]]
                              for r in returns_rows],
        "portfolio_summary": {k: port_s.get(k) for k in sorted(port_s)},
        "portfolio_daily": [[r["date"], round(float(r["equity"]), 4)]
                            for r in portfolio.get("daily") or []],
        "oos": oos.get("blocks"),
        "version_comparability": version_rows,
        "reconciliation": [r for r in recon.get("rows") or []],
    }


def build_mechanism_trades_rows(arms: dict, trades: list, selection: dict) -> list:
    """FIX1/F5：B0～B3 逐笔长表（B4 使用 returns_by_period.csv）。"""
    rows = []
    pbd = selection.get("picks_by_date") or {}

    def _add(arm_id, t, match_id="", opp=None):
        status = t.get("status")
        ret = t.get("ret_net_pct")
        gross = t.get("gross_ret_pct")
        fee_drag = ((float(ret) - float(gross)) if (ret is not None and gross is not None)
                    else None)
        nf_reason = ""
        if status == NO_FILL:
            nf_reason = (t.get("missing_reason") or t.get("exit_reason")
                         or "entry_no_fill_limit_up")
        pool_source = t.get("pool_source") or (
            (pbd.get(str(t.get("date")) or "") or {}).get("pool_source") or "")
        rows.append({
            "arm_id": arm_id, "date": t.get("date"), "code": t.get("code"),
            "status": status, "entry": t.get("entry"), "exit_date": t.get("exit_date"),
            "exit_price": t.get("exit_price"), "exit_reason": t.get("exit_reason"),
            "ret_net_pct": ret, "fee_drag_pct": fee_drag, "no_fill_reason": nf_reason,
            "opportunity_cost_pct": opp, "match_id": match_id,
            "pool_source": pool_source,
            "proxy_flag": (not bool(t.get("production_ready", False))),
        })

    for t in trades:
        _add("B0_baseline", t)
    for t in arms.get("b1_rows") or []:
        _add("B1_fixed_d1_1000", t)
    for t in arms.get("b2_rows") or []:
        match_id = "%s|%s" % (t.get("date"), t.get("matched_to") or "")
        _add("B2_matched_control", t, match_id=match_id)
    for t in arms.get("b3_rows") or []:
        opp = t.get("opportunity_cost_ret_pct") if t.get("status") == NO_FILL else None
        _add("B3_pullback_limit", t, opp=opp)
    return rows


def portfolio_audit_tables(portfolio: dict) -> dict:
    """FIX1/F5：组合原始明细表（供落盘与独立重算）。"""
    daily = portfolio.get("daily") or []
    fills = portfolio.get("fills") or []
    actual_fills = [f for f in fills if f.get("side") in ("BUY", "SELL")]
    closed = portfolio.get("closed_trades") or []
    no_fill = portfolio.get("no_fill_rows") or []
    open_rows = portfolio.get("open_positions") or []
    return {
        "daily": [{k: r.get(k) for k in PORTFOLIO_DAILY_FIELDS} for r in daily],
        "fills": [{k: f.get(k) for k in PORTFOLIO_FILL_FIELDS}
                  for f in sorted(actual_fills, key=lambda x: int(x.get("seq") or 0))],
        "closed_trades": [{k: t.get(k) for k in PORTFOLIO_CLOSED_FIELDS} for t in closed],
        "no_fill": [{k: r.get(k) for k in PORTFOLIO_NOFILL_FIELDS} for r in no_fill],
        "open_positions": [{k: r.get(k) for k in PORTFOLIO_OPEN_FIELDS} for r in open_rows],
    }


def build_fix_acceptance_matrix(summary, stats, arms, gate, sensitivity_rows,
                                portfolio_audit, recon, version) -> str:
    b4 = arms.get("arm_rows", {}).get("B4_period_decomp", {})
    paired = arms.get("paired_b1_b0") or {}
    pp = paired.get("paired_primary") or {}
    pd_ = paired.get("paired_daily_equal_sensitivity") or {}
    lines = ["# OSC-PIT-REBUILD-1-FIX1 验收整改矩阵（F1～F7）\n"]
    lines.append("| 项 | 代码/测试/产物 | 本次结果 | 剩余限制 |")
    lines.append("|---|---|---|---|")
    lines.append("| F1 B4加和净收益 | `decompose_trade_periods` 增加 contrib_*/additive_net_*；`returns_by_period.csv`；测试 B4 加和/篡改 | 最大加和残差 %s pp（容差 1e-7 pp）；all_additive_net_reconciled=%s；均值：D0 %s / 隔夜 %s / D+1早盘 %s / 残余 %s / 费拖 %s | 未闭合/缺数据不分解（显式计数）；分母/价格源仍为 proxy_replay |" % (
        _fmt(b4.get("max_abs_additive_net_residual_pct")),
        b4.get("all_additive_net_reconciled"),
        _fmt((b4.get("mean_additive_components_pct") or {}).get("contrib_d0_after10_pct")),
        _fmt((b4.get("mean_additive_components_pct") or {}).get("contrib_overnight_pct")),
        _fmt((b4.get("mean_additive_components_pct") or {}).get("contrib_d1_morning_pct")),
        _fmt((b4.get("mean_additive_components_pct") or {}).get("contrib_residual_pct")),
        _fmt((b4.get("mean_additive_components_pct") or {}).get("fee_drag_pct"))))
    lines.append("| F2 B1配对推断 | `build_paired_arm_stats`；`paired_mechanism_stats.json`；B1 arm 主口径改为配对 | common=%s, b0_only=%s, b1_only=%s, both_non=%s；配对差均值 %s%% CI %s；日等权配对 %s%% CI %s | 非共同样本未补 0（清单+边界敏感性）；CI 跨 0 仅写未检出明确差异 |" % (
        paired.get("common_resolved"), paired.get("b0_only_resolved"),
        paired.get("b1_only_resolved"), paired.get("both_non_resolved"),
        _fmt(pp.get("mean_pct")), _fmt_ci(pp.get("ci95")),
        _fmt(pd_.get("mean_pct")), _fmt_ci(pd_.get("ci95"))))
    lines.append("| F3 OOS/门槛 | `evaluate_recovery_gate` 全部实算 + OOS NA；`recovery_gate.json`；selected=0→BLOCKED_DATA | all_conditions_passed=%s；recovery_eligible=%s；production_change_authorized=%s | 无 confirmatory OOS；自然前向样本不足 |" % (
        gate.get("all_conditions_passed"), gate.get("recovery_eligible"),
        gate.get("production_change_authorized")))
    lines.append("| F4 冻结输入 | 工作区 `frozen_inputs/<content-dir>/`；新 manifest 记录 Temp 与工作区路径；A/B 共享 | frozen_root=%s；content_digest=%s | 只读副本仍在 validation 目录，占磁盘约 1.7GB |" % (
        summary.get("frozen_input_info", {}).get("workspace_root"),
        summary.get("frozen_input_info", {}).get("content_digest")))
    lines.append("| F5 组合/机制明细 | `portfolio_{daily,fills,closed_trades,no_fill,open_positions}.csv`、`portfolio_summary.json`、`mechanism_trades.csv`；`development` 对账 scope 分离 | portfolio_simulation_reconciled=%s；closed=%s no_fill=%s open=%s；总收益 %s%% 最大回撤 %s%% | 仍为 proxy_replay；卖出跌停封死延后事件仅在 daily 计数 |" % (
        portfolio_audit.get("all_reconciled"),
        (summary.get("key_results") or {}).get("portfolio_n_closed_trades"),
        (summary.get("key_results") or {}).get("portfolio_no_fill_count"),
        (summary.get("key_results") or {}).get("portfolio_n_open_positions"),
        _fmt((summary.get("key_results") or {}).get("portfolio_total_return_pct")),
        _fmt((summary.get("key_results") or {}).get("portfolio_max_drawdown_pct"))))
    s0, s1 = (sensitivity_rows + [{}, {}])[:2]
    lines.append("| F6 代理边界 | 保守 no_fill 措辞；`execution_sensitivity.csv` S0/S1；pool_source 分层与 universe 血缘列/NA 原因 | S0 no_fill=%s → S1 no_fill=%s（翻转 %s、一字板 %s 仍 no_fill）；S0 均值 %s%% → S1 %s%%；S1 为假设边界非真实可成交 | 无盘口数据；82 天当前宇宙重建非历史 as-of 宇宙 |" % (
        s0.get("n_no_fill"), s1.get("n_no_fill"), s1.get("n_flipped_from_no_fill"),
        s1.get("n_one_price_still_no_fill"), _fmt(s0.get("trade_weighted_mean_net_pct")),
        _fmt(s1.get("trade_weighted_mean_net_pct"))))
    lines.append("| F7 回归阻断 | `test_struct_prefetch_equivalence.py` 隔离加固+元数据断言；`regression_results.txt` | 见 `regression_results.txt`（fast/full 实测待写入） | 需 GUI/main 退出、工作区静止下运行 |")
    lines.append("")
    lines.append("- 生产裁决仍为：当前没有生产级正期望证据，恢复条件未满足；全部 selected 仍 proxy_replay。")
    return "\n".join(lines)


def _check_revision_conflict(out_dir: Path, digest: str):
    dg_fp = out_dir / "core_digest.json"
    if not dg_fp.exists():
        return
    try:
        old = json.loads(dg_fp.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    old_d = old.get("core_digest")
    if old_d and old_d != digest:
        raise RuntimeError(
            "REVISION_CONFLICT: output dir %s already has a different core digest (%s != %s); "
            "input/code change must use a new run_id/revision — refuse to overwrite old results"
            % (out_dir, old_d[:12], digest[:12]))


def run_rebuild(bundle: dict, cfg: dict | None = None, out_dir=None,
                run_id: str | None = None, write_manifest: bool = True) -> dict:
    """完整研究重放：Phase A 选股冻结 → Phase B 退出 → 统计/机制/组合/OOS → 产物（FIX1 整改版）。

    输出只写 `out_dir`；不写生产树。
    """
    cfg = {**DEFAULT_CONFIG, **(cfg or {})}
    out = Path(out_dir) if out_dir is not None else None
    if out is None:
        raise ValueError("out_dir is required")
    run_id = run_id or out.name
    bundle = dict(bundle)
    if "_daily_prep" not in bundle:
        bundle["_daily_prep"] = prepare_daily(bundle.get("daily") or {})
    view = MarketView(bundle, cfg)
    # ── 预注册（先落盘/hash，后跑选股与机制结果）──
    prereg = build_preregistration(cfg, bundle)
    prereg_bytes = preregistration_bytes(prereg)
    prereg_hash = hashlib.sha256(prereg_bytes).hexdigest()
    out.mkdir(parents=True, exist_ok=True)
    if not (out / "core_digest.json").exists():
        _write_bytes(out / "preregistration.json", prereg_bytes)
    bundle["_prereg"] = prereg
    validate_arms_against_preregistration({**cfg}, prereg)
    # ── Phase A：选股（不读未来）──
    selection = select_dates(bundle, cfg, view)
    # ── Phase B：退出（top4 冻结后才读未来）──
    trades = build_trades(bundle, cfg, view, selection)
    # ── 统计 / 机制 / 分解 ──
    stats = build_statistics(trades, selection, bundle, cfg)
    arms = run_mechanism_arms(bundle, cfg, view, selection, trades, prereg_hash)
    # ── 组合 / 敏感性 / OOS / 对账 / 版本 / 门槛 ──
    portfolio = run_portfolio_replay(bundle, cfg, view, selection, trades)
    port_audit = build_portfolio_audit(portfolio, cfg, view.calendar)
    sens_rows, sens_extra = build_execution_sensitivity(bundle, cfg, view, selection,
                                                        trades, portfolio)
    oos = build_oos_results(trades, cfg, stats)
    version = build_version_comparability(bundle.get("positions") or {},
                                          bundle.get("attribution_summary"))
    recon = build_account_reconciliation(bundle)
    stats["account_reconciliation"] = {
        "snapshot_reconciled": recon["snapshot_reconciled"],
        "cumulative_reconciled": recon["cumulative_reconciled"],
        "osc_exact_return_allowed": recon["osc_exact_return_allowed"],
        "osc_exact_return_reported": recon["osc_exact_return_reported"],
        "unreconciled_gap_yuan": recon["unreconciled_gap_yuan"],
        "note": recon["note"],
    }
    stats["portfolio_reconciliation"] = {
        "all_reconciled": port_audit["all_reconciled"],
        "checks": {r["check"]: r["status"] for r in port_audit["rows"]},
    }
    gate = evaluate_recovery_gate(trades, stats, portfolio, oos, cfg,
                                  bundle=bundle, version=version)
    stats["recovery_gate"] = gate
    # ── 逐笔明细表 ──
    mech_trades = build_mechanism_trades_rows(arms, trades, selection)
    port_tables = portfolio_audit_tables(portfolio)
    # ── 核心 digest + revision 冲突检查 ──
    core_payload = _core_payload(
        selection, trades, stats, arms, portfolio, oos,
        arms["b4_returns_by_period_rows"], version["rows"], recon, prereg_hash, cfg)
    core_payload["mechanism_trades_digest"] = deterministic_digest(
        json_safe(mech_trades))
    core_payload["execution_sensitivity_digest"] = deterministic_digest(
        json_safe(sens_rows))
    core_payload["paired_mechanism_stats"] = json_safe(arms.get("paired_b1_b0"))
    core_payload["recovery_gate"] = json_safe(gate)
    core_payload["portfolio_audit_tables_digest"] = deterministic_digest(
        json_safe(port_tables))
    core_payload["portfolio_audit_rows"] = json_safe(port_audit["rows"])
    digest = deterministic_digest(json_safe(core_payload))
    _check_revision_conflict(out, digest)
    # ── 写基础产物 ──
    _write_bytes(out / "preregistration.json", prereg_bytes)
    assert hashlib.sha256(prereg_bytes).hexdigest() == prereg_hash
    _write_csv(out / "source_inventory.csv", bundle.get("input_records") or [],
               ["path", "source_path", "frozen_path", "role", "size", "sha256",
                "mtime_iso", "event_date", "visible_time"])
    _write_csv(out / "data_quality.csv", list(selection["date_stats"].values()))
    _write_csv(out / "selection_log.csv", selection["logs"])
    _write_csv(out / "trades.csv", trades, TRADE_FIELDS)
    _write_csv(out / "returns_by_period.csv", arms["b4_returns_by_period_rows"],
               RETURNS_BY_PERIOD_FIELDS)
    _write_json(out / "statistics.json", stats)
    _write_csv(out / "version_comparability.csv", version["rows"])
    # 组合原始明细（FIX1/F5）
    _write_csv(out / "portfolio_daily.csv", port_tables["daily"], PORTFOLIO_DAILY_FIELDS)
    _write_csv(out / "portfolio_fills.csv", port_tables["fills"], PORTFOLIO_FILL_FIELDS)
    _write_csv(out / "portfolio_closed_trades.csv", port_tables["closed_trades"],
               PORTFOLIO_CLOSED_FIELDS)
    _write_csv(out / "portfolio_no_fill.csv", port_tables["no_fill"], PORTFOLIO_NOFILL_FIELDS)
    _write_csv(out / "portfolio_open_positions.csv", port_tables["open_positions"],
               PORTFOLIO_OPEN_FIELDS)
    # 对账：真实账户 vs 组合仿真分 scope，不混用
    recon_all = ([{"scope": "account_vs_ledger", **r} for r in recon["rows"]]
                 + [{"scope": "account_vs_ledger_detail", "check": "ledger_open_detail", **r}
                    for r in recon["open_rows"]]
                 + list(port_audit["rows"]))
    _write_csv(out / "portfolio_reconciliation.csv", recon_all)
    # 机制结果与逐笔
    mech_rows = []
    for aid in arms["arm_order"]:
        row = dict(arms["arm_rows"][aid])
        for k in ("match_failed_details",):
            if k in row:
                row[k] = json.dumps(row[k], ensure_ascii=False)
        if "control_reason_counts" in row and isinstance(row["control_reason_counts"], dict):
            row["control_reason_counts"] = json.dumps(row["control_reason_counts"], ensure_ascii=False)
        if "mean_components_pct" in row and isinstance(row["mean_components_pct"], dict):
            for kk, vv in row["mean_components_pct"].items():
                row["mean_comp_" + kk] = vv
            del row["mean_components_pct"]
        row["preregistration_file_sha256"] = prereg_hash
        mech_rows.append(row)
    _write_csv(out / "mechanism_results.csv", mech_rows)
    _write_csv(out / "mechanism_trades.csv", mech_trades, MECH_TRADE_FIELDS)
    _write_csv(out / "execution_sensitivity.csv", sens_rows, EXEC_SENS_FIELDS)
    _write_json(out / "paired_mechanism_stats.json", arms.get("paired_b1_b0"))
    _write_json(out / "recovery_gate.json", gate)
    _write_json(out / "oos_results.json", oos)
    # 组合摘要（含输入/代码哈希与内部对账）
    # FIX2/F5.1：哈希来自本次实际 frozen_input_manifest.json（同源失败关闭，见 resolve_input_manifest_sha256）
    input_manifest_sha256, input_manifest_sha_error = resolve_input_manifest_sha256(bundle)
    port_summary = dict(portfolio.get("summary") or {})
    port_summary.update({
        "sample_window": [cfg.get("start_date"), cfg.get("end_date")],
        "config": portfolio.get("config"),
        "input_manifest_sha256": input_manifest_sha256,
        "input_manifest_sha256_valid": bool(input_manifest_sha256 and not input_manifest_sha_error),
        "code_files": bundle.get("code_files") or [],
        "audit_reconciliation": {r["check"]: r["status"] for r in port_audit["rows"]},
        "portfolio_simulation_reconciled": bool(port_audit["all_reconciled"]),
        "production_ready": False,
        "note": "proxy portfolio replay; summary fully recomputable from portfolio_*.csv",
    })
    if input_manifest_sha_error:
        port_summary["input_manifest_sha256_error"] = input_manifest_sha_error
    _write_json(out / "portfolio_summary.json", port_summary)
    # 最终状态：selected=0 → BLOCKED_DATA；冻结清单哈希缺失/非法/不可读 → 同样 BLOCKED_DATA（失败关闭）
    selected_n = int(stats["funnel"]["selected"])
    blocked_reasons = []
    if selected_n == 0:
        final_status = FINAL_STATUS_BLOCKED
        blocked_reasons.append("selected=0: no picked trades (empty sample); artifacts keep headers/manifest")
    else:
        final_status = FINAL_STATUS_READY
    if input_manifest_sha_error:
        final_status = FINAL_STATUS_BLOCKED
        blocked_reasons.append("input_manifest_sha256: %s" % input_manifest_sha_error)
    if stats["funnel"]["resolved"] == 0:
        blocked_reasons.append("resolved=0: no resolved trades; recovery gate cannot pass")
    if not oos.get("confirmatory_oos_available"):
        blocked_reasons.append("confirmatory_oos_not_available")
    if not port_audit["all_reconciled"]:
        blocked_reasons.append("portfolio_simulation_reconciliation_failed")
    if selected_n == 0:
        status_note = "BLOCKED_DATA: selected=0，保留空表表头/原因/Manifest，不伪造完成。"
    elif input_manifest_sha_error:
        status_note = ("BLOCKED_DATA: 冻结输入清单哈希无法验证（%s），不产出可提交审核状态。"
                       % input_manifest_sha_error)
    else:
        status_note = ("研究底座/机制/组合/OOS 产物已生成并代理分层；历史数据缺 VWAP/1min ⇒ 全部 "
                       "proxy_replay，无 production-grade 证据；不构成生产通过或恢复许可。")
    summary = {
        "research_id": "OSC-PIT-REBUILD-1",
        "fix_version": cfg.get("fix1_version", "osc-pit-rebuild-1-fix2-v1"),
        "version_id": cfg.get("version_id"),
        "run_id": run_id,
        "research_only": True,
        "production_change_authorized": False,
        "production_ready": False,
        "final_status": final_status,
        "status_note": status_note,
        "input_manifest_sha256": input_manifest_sha256,
        "input_manifest_sha256_error": input_manifest_sha_error,
        "blocked_reasons": blocked_reasons,
        "deliverable_status": {
            "P0_research_base": "complete",
            "P1_mechanism_arms": "complete",
            "P2_oos_confirmatory": oos.get("status"),
            "P2_portfolio_replay": "proxy_complete",
            "portfolio_simulation_reconciliation": ("reconciled" if port_audit["all_reconciled"]
                                                    else "UNRECONCILED"),
            "account_reconciliation": ("reconciled" if recon["cumulative_reconciled"]
                                       else "UNRECONCILED"),
        },
        "funnel": stats["funnel"],
        "key_results": {
            "trade_weighted_mean_net_pct": stats.get("trade_weighted", {}).get("mean_pct"),
            "trade_weighted_ci95": stats.get("trade_weighted", {}).get("ci95"),
            "daily_equal_mean_net_pct": stats.get("daily_equal_weight", {}).get("mean_pct"),
            "daily_equal_ci95": stats.get("daily_equal_weight", {}).get("ci95"),
            "time_block_ci95": stats.get("time_block_sensitivity", {}).get("ci95"),
            "mature_sample_trade_weighted_mean_net_pct":
                (stats.get("mature_sample_sensitivity", {}) or {}).get("trade_weighted", {}).get("mean_pct"),
            "execution_grade_production_ready": bool((stats.get("execution_grade") or {}).get("production_ready")),
            "execution_grade_proxy_ratio": (stats.get("execution_grade") or {}).get("proxy_ratio"),
            "portfolio_total_return_pct": portfolio["summary"]["total_return_pct"],
            "portfolio_max_drawdown_pct": portfolio["summary"]["max_drawdown_pct"],
            "portfolio_n_closed_trades": portfolio["summary"]["n_closed_trades"],
            "portfolio_no_fill_count": portfolio["summary"]["no_fill_count"],
            "portfolio_n_open_positions": portfolio["summary"]["n_open_positions"],
            "portfolio_daily_return_ci95": portfolio["summary"].get("daily_return_ci95"),
            "portfolio_simulation_reconciled": port_audit["all_reconciled"],
            "account_cumulative_reconciled": recon["cumulative_reconciled"],
            "account_unreconciled_gap_yuan": recon["unreconciled_gap_yuan"],
            "osc_exact_return_reported": False,
            "paired_b1_minus_b0_mean_pct": (arms.get("paired_b1_b0", {})
                                            .get("paired_primary", {}).get("mean_pct")),
            "paired_b1_minus_b0_ci95": (arms.get("paired_b1_b0", {})
                                        .get("paired_primary", {}).get("ci95")),
            "b4_additive_max_abs_residual_pct":
                (arms.get("b4_summary") or {}).get("max_abs_additive_net_residual_pct"),
            "b4_all_additive_net_reconciled":
                (arms.get("b4_summary") or {}).get("all_additive_net_reconciled"),
            "b4_additive_components_mean_pct":
                (arms.get("b4_summary") or {}).get("mean_additive_components_pct"),
            "execution_sensitivity_S0_trade_weighted_mean_pct":
                (sens_rows[0] or {}).get("trade_weighted_mean_net_pct") if sens_rows else None,
            "execution_sensitivity_S1_trade_weighted_mean_pct":
                (sens_rows[1] or {}).get("trade_weighted_mean_net_pct") if len(sens_rows) > 1 else None,
            "execution_sensitivity_S1_portfolio_total_return_pct":
                (sens_rows[1] or {}).get("portfolio_total_return_pct") if len(sens_rows) > 1 else None,
            "by_pool_source": stats.get("by_pool_source"),
            "recovery_all_conditions_passed": gate.get("all_conditions_passed"),
        },
        "mechanism_arms": {k: {kk: v.get(kk) for kk in (
            "n_selected", "n_resolved", "n_open_censored", "n_missing_data", "n_no_fill",
            "trade_weighted_mean_net_pct", "trade_weighted_ci95_low", "trade_weighted_ci95_high",
            "daily_equal_mean_net_pct", "paired_diff_mean_pct", "paired_diff_ci95_low",
            "paired_diff_ci95_high", "common_resolved_n", "b0_only_resolved_n",
            "b1_only_resolved_n", "both_non_resolved_n", "paired_daily_equal_mean_pct",
            "paired_daily_equal_ci95_low", "paired_daily_equal_ci95_high",
            "paired_boundary_lower_mean_pct", "paired_boundary_upper_mean_pct",
            "matched_pairs", "match_failed", "n_filled",
            "n_no_fill_limit_not_touched", "opportunity_cost_mean_ret_pct",
            "n_decomposed", "all_reconciled", "all_additive_net_reconciled",
            "all_multiplicative_gross_reconciled", "max_abs_additive_net_residual_pct",
            "mean_comp_contrib_d0_after10_pct", "mean_comp_contrib_overnight_pct",
            "mean_comp_contrib_d1_morning_pct", "mean_comp_contrib_residual_pct",
            "mean_comp_fee_drag_pct")}
            for k, v in arms["arm_rows"].items()},
        "recovery_gate": gate,
        "preregistration_sha256": prereg_hash,
        "core_digest": digest,
        "protected_files_unchanged": bundle.get("protected_files_unchanged"),
        "frozen_input_info": bundle.get("freeze_info") or {},
        "version_comparability": {
            "all_versions_combinable": version["all_versions_combinable"],
            "unversioned_closed": version["unversioned_closed"],
            "note": "仅分层描述；旧规则/旧版本样本不并入当前版本绩效",
        },
        "limitations": [
            "历史 30min/5min 缓存无 amount 字段；production decision 快照 (2026-10-19..12-25) 的 picked 行缺 low/close/vwap/prev_close/ma20 字段（D6 血缘缺口），入选交易入场棒改用 30min 10:00 棒 + 显式 VWAP 代理；failed 行带精确快照字段仅用于闸门复现审计。全样本缺 1min 可成交路径与 amount/VWAP ⇒ 全部 proxy_replay，production_ready=false。",
            "30min/5min 缓存覆盖起止按股票不同（部分结束于 12-04 等），缺棒按 missing_data/halt 显式记录，未零填充。",
            "14:50 止损/到期用 15:00 收盘近似；10:00 买入以 10:00 收盘价近似成交；未建模盘口冲击与真实滑点（滑点仅组合仿真 10bp 假设敏感性）。",
            "涨停 10:00 no_fill 为保守代理规则（10:00 收盘=涨停价且 high=close），不是盘口排队事实；S1 仅假设边界，不是真实可成交。",
            "82 天无生产快照日使用 current_universe_reconstructed（当前 meta/watchlist/board map 回溯），universe_pit_pass=false，无历史 as-of 宇宙快照；price_pit_pass=true 不等于 universe_pit_pass=true。",
            "B1 相对 B0 仅以共同样本配对差及日期整簇 CI 解释；不同 resolved 集合条件均值差与单臂 CI 不作差异结论；非共同样本不补 0。",
            "OOS 仅为描述性时间块，非 confirmatory OOS；OOS 门槛在无 confirmatory OOS 时 NA/FAIL，不得用全样本 B0 冒充。",
            "自然仿真当前版本仅 1 笔闭合，样本远不足；账户权益累计变动与账本 PnL 未对账（见 portfolio_reconciliation.csv scope=account_vs_ledger），不输出 OSC 精确收益率。",
            "PIT 重放不是样本外验证；无 confirmatory OOS，无生产恢复许可。",
        ],
        "no_actions_taken": [
            "未创建/修改 KILL_SWITCH", "未停开新仓/调仓/改预算",
            "未重启 GUI 或任何进程", "未修改生产代码/配置/账本/缓存",
            "未提交 Git", "未执行任何真实或模拟委托",
        ],
    }
    _write_json(out / "summary.json", summary)
    _write_json(out / "core_digest.json", {
        "core_digest": digest,
        "preregistration_sha256": prereg_hash,
        "payload_components_sha256": {
            k: deterministic_digest(v) for k, v in sorted(core_payload.items())
        },
    })
    _write_text(out / "decision.md", build_decision_md(summary, stats, arms, oos,
                                                       portfolio, recon, version,
                                                       gate=gate, sens_rows=sens_rows))
    _write_text(out / "fix_acceptance_matrix.md",
                build_fix_acceptance_matrix(summary, stats, arms, gate, sens_rows,
                                            port_audit, recon, version))
    if write_manifest:
        artifacts = {}
        for fn in _ARTIFACTS:
            fp = out / fn
            if fp.exists():
                artifacts[fn] = {"size": fp.stat().st_size, "sha256": sha256_file(fp)}
        manifest = build_manifest(bundle, cfg, run_id, out, artifacts)
        _write_json(out / "run_manifest.json", manifest)
    return {
        "run_id": run_id, "out_dir": str(out), "final_status": final_status,
        "summary": summary, "statistics": stats, "arms": arms,
        "portfolio": portfolio, "portfolio_audit": port_audit,
        "execution_sensitivity": sens_rows, "mechanism_trades": mech_trades,
        "oos": oos, "reconciliation": recon, "version": version,
        "recovery_gate": gate, "core_digest": digest,
        "preregistration_sha256": prereg_hash, "selection": selection,
        "trades": trades,
    }

def _write_text(path: Path, text: str):
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _write_bytes(path: Path, data: bytes):
    with path.open("wb") as f:
        f.write(data)


def build_decision_md(summary, stats, arms, oos, portfolio, recon, version,
                      gate=None, sens_rows=None) -> str:
    tw = stats.get("trade_weighted", {}) or {}
    dw = stats.get("daily_equal_weight", {}) or {}
    fut = stats.get("funnel", {}) or {}
    lines = []
    lines.append("# OSC-PIT-REBUILD-1-FIX1 研究决策摘要（自动生成）\n")
    lines.append("- 最终状态：`%s`" % summary["final_status"])
    lines.append("- 研究性质：`research_only=true` / `production_change_authorized=false` / `production_ready=false`")
    lines.append("- 样本窗口：%s ~ %s" % tuple(stats.get("sample_window") or ["", ""]))
    lines.append("")
    lines.append("## 样本漏斗\n")
    lines.append("- selected=%s resolved=%s open_censored=%s missing_data=%s no_fill=%s" % (
        fut.get("selected"), fut.get("resolved"), fut.get("open_censored"),
        fut.get("missing_data"), fut.get("no_fill")))
    lines.append("- 执行数据等级：production_grade=%s / proxy_replay=%s（proxy_ratio=%s）" % (
        stats.get("execution_grade", {}).get("n_production_grade"),
        stats.get("execution_grade", {}).get("n_proxy_replay"),
        _fmt(stats.get("execution_grade", {}).get("proxy_ratio"))))
    lines.append("- no_fill 口径：保守代理规则（10:00 收盘=涨停价且 high=close 记为未成交），非盘口排队事实；S1 敏感性见 execution_sensitivity.csv")
    lines.append("")
    lines.append("## 核心统计（resolved_only，proxy_replay）\n")
    lines.append("- 逐笔加权均值：%s%%；按入场日整簇 95%% CI %s" % (
        _fmt(tw.get("mean_pct")), _fmt_ci(tw.get("ci95"))))
    lines.append("- 日等权组合均值：%s%%；日期整簇 95%% CI %s" % (
        _fmt(dw.get("mean_pct")), _fmt_ci(dw.get("ci95"))))
    lines.append("- 时间块（5日循环块）95%% CI %s" % _fmt_ci(
        (stats.get("time_block_sensitivity") or {}).get("ci95")))
    lines.append("- 中位/胜率/标准差：%s%% / %s%% / %s%%" % (
        _fmt(tw.get("median_pct")), _fmt(tw.get("win_rate_pct")), _fmt(tw.get("std_pct"))))
    lines.append("- 按 pool_source 分层（均值/CI）：")
    for src, b in (stats.get("by_pool_source") or {}).items():
        lines.append("  - %s：selected=%s resolved=%s no_fill=%s missing=%s mean=%s%% CI=%s" % (
            src, b.get("selected"), b.get("resolved"), b.get("no_fill"), b.get("missing_data"),
            _fmt(b.get("trade_weighted_mean_net_pct")), _fmt_ci(b.get("trade_weighted_ci95"))))
    lines.append("")
    lines.append("## 机制臂（均 proxy_replay，production_ready=false）\n")
    for aid, row in (summary.get("mechanism_arms") or {}).items():
        lines.append("- **%s**：n=%s resolved=%s mean=%s%% CI=[%s, %s]" % (
            aid, row.get("n_selected"), row.get("n_resolved"),
            _fmt(row.get("trade_weighted_mean_net_pct")),
            _fmt(row.get("trade_weighted_ci95_low")),
            _fmt(row.get("trade_weighted_ci95_high"))))
    b1 = (summary.get("mechanism_arms") or {}).get("B1_fixed_d1_1000") or {}
    if b1.get("common_resolved_n") is not None:
        ci = [b1.get("paired_diff_ci95_low"), b1.get("paired_diff_ci95_high")]
        crosses = (ci[0] is not None and ci[1] is not None and ci[0] <= 0 <= ci[1])
        lines.append("- **B1 vs B0 配对差（主口径）**：common_resolved=%s / b0_only=%s / b1_only=%s / both_non=%s；逐笔配对差均值 %s%%（中位 %s%%，95%% 配对日期簇 CI %s）；日等权配对均值 %s%% CI %s；结论：%s" % (
            b1.get("common_resolved_n"), b1.get("b0_only_resolved_n"),
            b1.get("b1_only_resolved_n"), b1.get("both_non_resolved_n"),
            _fmt(b1.get("paired_diff_mean_pct")), _fmt(b1.get("paired_diff_median_pct")),
            _fmt_ci(ci), _fmt(b1.get("paired_daily_equal_mean_pct")),
            _fmt_ci([b1.get("paired_daily_equal_ci95_low"), b1.get("paired_daily_equal_ci95_high")]),
            "未检出明确差异（CI 跨 0；不等同证明无差异）" if crosses else "见配对差 CI"))
        lines.append("- 已撤回：首轮基于 B0/B1 不同 resolved 条件均值差的“改善约 +0.41pp”与“单臂 CI 跨 0 即差异不显著”；非共同闭合样本不补 0。")
    b2 = (summary.get("mechanism_arms") or {}).get("B2_matched_control") or {}
    if b2.get("matched_pairs") is not None:
        lines.append("- B2 配对差：%s%%（95%% CI [%s, %s]），匹配 %s / 失败 %s" % (
            _fmt(b2.get("paired_diff_mean_pct")), _fmt(b2.get("paired_diff_ci95_low")),
            _fmt(b2.get("paired_diff_ci95_high")), b2.get("matched_pairs"),
            b2.get("match_failed")))
    b3 = (summary.get("mechanism_arms") or {}).get("B3_pullback_limit") or {}
    if b3.get("n_filled") is not None:
        lines.append("- B3 回踩限价：成交 %s / 未触 no_fill %s；未触机会成本均值 %s%%" % (
            b3.get("n_filled"), b3.get("n_no_fill_limit_not_touched"),
            _fmt(b3.get("opportunity_cost_mean_ret_pct"))))
    b4 = (summary.get("mechanism_arms") or {}).get("B4_period_decomp") or {}
    if b4.get("n_decomposed") is not None:
        lines.append("- B4 加和净收益拆分（均值%%）：D10:00后 %s / 隔夜 %s / D+1早盘 %s / 残余 %s / 费用 %s；additive_net_reconciled=%s；最大|残差|=%s pp；multiplicative_gross=%s" % (
            _fmt(b4.get("mean_comp_contrib_d0_after10_pct")),
            _fmt(b4.get("mean_comp_contrib_overnight_pct")),
            _fmt(b4.get("mean_comp_contrib_d1_morning_pct")),
            _fmt(b4.get("mean_comp_contrib_residual_pct")),
            _fmt(b4.get("mean_comp_fee_drag_pct")),
            b4.get("all_additive_net_reconciled"),
            _fmt(b4.get("max_abs_additive_net_residual_pct")),
            b4.get("all_multiplicative_gross_reconciled")))
    if sens_rows:
        s0, s1 = sens_rows[0], sens_rows[1] if len(sens_rows) > 1 else {}
        lines.append("- F6 涨停 no_fill 敏感性（假设边界，非真实可成交）：S0 no_fill=%s 均值=%s%% 组合=%s%%；S1 no_fill=%s（翻转 %s、一字板 %s 仍 no_fill）均值=%s%% 组合=%s%%" % (
            s0.get("n_no_fill"), _fmt(s0.get("trade_weighted_mean_net_pct")),
            _fmt(s0.get("portfolio_total_return_pct")), s1.get("n_no_fill"),
            s1.get("n_flipped_from_no_fill"), s1.get("n_one_price_still_no_fill"),
            _fmt(s1.get("trade_weighted_mean_net_pct")),
            _fmt(s1.get("portfolio_total_return_pct"))))
    lines.append("")
    lines.append("## 组合仿真与对账\n")
    ps = portfolio.get("summary", {}) if isinstance(portfolio, dict) else {}
    lines.append("- 组合（proxy_replay，含 10bp/边滑点、5元最低佣金、整手/预算/T+1/涨跌停/停牌）：总收益 %s%%，最大回撤 %s%%，闭合 %s 笔，未成交 %s 笔（原因 %s）；可由 portfolio_*.csv 重算" % (
        _fmt(ps.get("total_return_pct")), _fmt(ps.get("max_drawdown_pct")),
        ps.get("n_closed_trades"), ps.get("no_fill_count"), ps.get("no_fill_reason_counts")))
    lines.append("- 组合内部对账：cash+mv=equity %s；initial+pnl=equity %s；日收益 CI %s" % (
        ps.get("reconciliation_cash_plus_mv_equals_equity"),
        ps.get("reconciliation_initial_plus_pnl_equals_equity"),
        _fmt_ci(ps.get("daily_return_ci95"))))
    lines.append("- 真实账户 vs 账本（scope=account_vs_ledger，与组合仿真对账分开）：快照对账=%s，累计对账=%s，差额=%s 元；禁止输出 OSC 精确收益率（osc_exact_return_reported=false）" % (
        recon.get("snapshot_reconciled"), recon.get("cumulative_reconciled"),
        _fmt(recon.get("unreconciled_gap_yuan"))))
    lines.append("")
    lines.append("## 样本外与恢复门槛\n")
    lines.append("- OOS 状态：`%s`（descriptive only，confirmatory=%s；confirmatory_oos_available=%s）" % (
        oos.get("status"), oos.get("confirmatory_oos_claim"), oos.get("confirmatory_oos_available")))
    gate = gate or summary.get("recovery_gate") or {}
    lines.append("- 恢复资格：recovery_eligible=`%s` / all_conditions_passed=`%s`；production_change_authorized=false / canary_not_authorized=true" % (
        gate.get("recovery_eligible"), gate.get("all_conditions_passed")))
    for c in gate.get("conditions") or []:
        extra = ""
        if c.get("condition") == "oos_net_mean_above_frozen_threshold":
            extra = " observed=%s na_reason=%s" % (c.get("observed"), c.get("na_reason"))
        elif c.get("condition") == "portfolio_estimand_ci95_lower_gt_zero":
            extra = " observed=%s" % json.dumps(c.get("observed"), ensure_ascii=False)
        elif c.get("condition") == "natural_forward_same_version_sufficient":
            extra = " observed=%s" % json.dumps(c.get("observed"), ensure_ascii=False)
        elif c.get("condition") == "data_completeness_and_manifest":
            extra = " observed=%s" % json.dumps(c.get("observed"), ensure_ascii=False)
        lines.append("  - [%s] %s%s" % ("PASS" if c.get("passed") else "FAIL",
                                        c.get("condition"), extra))
    lines.append("")
    lines.append("## 版本边界\n")
    for r in version.get("rows") or []:
        lines.append("- %s / %s：n=%s mean=%s%%；可合并=%s（%s）" % (
            r.get("version"), r.get("status"), r.get("n"), _fmt(r.get("mean_price_ret_pct")),
            r.get("combinable_with_current"), r.get("non_combinable_reason")))
    lines.append("")
    lines.append("## 边界与后续\n")
    for lim in summary.get("limitations") or []:
        lines.append("- " + lim)
    lines.append("")
    lines.append("本任务未自动停开新仓、未恢复生产、未改参数、未执行任何委托；是否进入独立前向/canary 审核由 owner 决定。\n")
    return "\n".join(lines)

def _fmt(x):
    if x is None:
        return "NA"
    try:
        return "%.4f" % float(x)
    except (TypeError, ValueError):
        return str(x)


def _fmt_ci(ci):
    if not ci or len(ci) < 2 or ci[0] is None or ci[1] is None:
        return "NA"
    return "[%.4f, %.4f]" % (float(ci[0]), float(ci[1]))
