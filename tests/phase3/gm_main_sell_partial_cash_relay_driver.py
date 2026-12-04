# -*- coding: utf-8 -*-
"""真 gm_main.on_order_status + 真 fillbackfill 的 SELL status=2→3 离线接力回放。

账户、行情、gm.api 全部为 mock；bridge、审计、OSC 账本均指向临时目录。
只验证累计成交差额和固定 10:00 快照现金接力，不触发真实柜台或网络。
"""
import atexit
import copy
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(os.environ.get("SMOKE_ROOT") or Path(__file__).resolve().parents[2])
TMP = Path(tempfile.mkdtemp(prefix="gm_sell_partial_cash_relay_"))
BRIDGE = TMP / "bridge"
os.environ["GM_BRIDGE_DIR"] = str(BRIDGE)
os.environ["SUPERTRADER_ROOT"] = str(ROOT)
AUTO = ROOT / "execution" / "auto"
for path in (str(ROOT), str(AUTO)):
    if path not in sys.path:
        sys.path.insert(0, path)

from tests.phase3.test_osc_cash_relay import (  # noqa: E402
    AccountGateway, FakeRT, CANDIDATES, BARS, DATA_STATUS,
    BASELINE, DATE, SELL_CODE, _at)
from oversold_gap_confirm import executor, hooks, order_intents  # noqa: E402


gm_api = types.ModuleType("gm.api")
for key, value in {
    "MODE_LIVE": 1, "MODE_BACKTEST": 2,
    "ADJUST_PREV": 1, "ADJUST_NONE": 0,
    "OrderSide_Buy": 1, "OrderSide_Sell": 2,
    "OrderType_Market": 1, "OrderType_Limit": 2,
    "PositionEffect_Open": 1, "PositionEffect_Close": 2,
    "PositionSide_Long": 1,
}.items():
    setattr(gm_api, key, value)


def _no_sdk(*args, **kwargs):
    raise AssertionError("本回放不得触发任何真实 SDK 调用: %r %r" % (args, kwargs))


for name in ("order_volume", "get_instruments", "run"):
    setattr(gm_api, name, _no_sdk)
gm_api.subscribe = lambda **kwargs: None
gm_api.history_n = lambda **kwargs: []
gm_api.history = lambda **kwargs: []
gm_api.current = lambda *args, **kwargs: []
gm_api.get_orders = lambda *args, **kwargs: []
sys.modules["gm.api"] = gm_api

spec = importlib.util.spec_from_file_location(
    "gm_main_sell_partial_cash_relay", str(AUTO / "gm_main.py"))
GM = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = GM
spec.loader.exec_module(GM)
try:
    atexit.unregister(GM._gm_atexit_banner)
except Exception:
    pass

BOOK = TMP / "osc_book"
BOOK.mkdir(parents=True, exist_ok=True)
GM._OSC_BOOK_DIR = str(BOOK)
GM.OSC_RT.book_dir = str(BOOK)
GM._AUDIT_LOG_PATH = str(TMP / "backtrace.jsonl")
GM._AUDIT_MIRROR_PATH = str(TMP / "auto_backtrace.jsonl")
FB = GM._osc_fillbackfill
SYMBOL = "SHSE." + SELL_CODE
ORDER_ID = "sell-partial-relay-1"


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _journal():
    path = BOOK / FB.JOURNAL_FILE
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _bridge_events():
    events = []
    for path in sorted(BRIDGE.glob("events_*.jsonl")):
        with open(path, encoding="utf-8") as f:
            events.extend(json.loads(line) for line in f if line.strip())
    return events


def _book_tree_bytes():
    return {str(path.relative_to(BOOK)): path.read_bytes()
            for path in sorted(BOOK.rglob("*")) if path.is_file()}


# 早盘卖单已挂 1000，真实账户基线与固定 10:00 候选快照均使用既有测试夹具。
gw = AccountGateway(BASELINE)
rt = FakeRT(str(BOOK), gw)
hooks.reset_day(DATE)
hooks._STATE.update(prepare=True, morning=True, candidates=copy.deepcopy(CANDIDATES),
                    prescreen_meta={"universe": "mock", "board_top_n": 5})
hooks._STATE["morning_cash"] = {
    "version": 1, "date": DATE, "baseline_captured": True,
    "baseline_available": BASELINE, "execution_started": True,
    "confirmed_net_proceeds": 0.0, "target_available": None,
    "awaiting_codes": [SELL_CODE], "terminal_codes": []}
hooks.save_day_state(rt, DATE)
_write_json(BOOK / ("sells_morning_%s.json" % DATE), {"date": DATE, "sells": [{
    "code": SELL_CODE, "symbol": SYMBOL, "side": "SELL", "order_id": ORDER_ID,
    "reason": "pop_sell", "price": 100.0, "qty_placed": 1000,
    "status": "submitted", "filled_qty": 0, "filled_price": None,
    "qty_remaining": 1000, "fee_est": 0.0, "message": "",
    "intent_id": "intent-" + ORDER_ID}], "summary": {}})
_write_json(BOOK / "positions.json", {"updated_at": "", "closed": {}, "open": {
    SELL_CODE: {"entry_date": "2026-12-02", "entry_price": 90.0,
                "qty": 1000, "days_held": 0}}})
order_intents.upsert_fill_record(
    str(BOOK), DATE, _read_json(BOOK / ("sells_morning_%s.json" % DATE))["sells"][0],
    creating=True)

# 真实孤儿闸读取事件桥；只给本策略卖单写 order 意向，绝不调用下单 SDK。
GM.write_order(DATE + " 09:59:59", SELL_CODE, "SELL", 1000, 100.0,
               order_id=ORDER_ID, order_type="osc")
ctx = SimpleNamespace(
    mode=GM.MODE_LIVE, now=datetime(2026, 12, 3, 10, 0, 30),
    executed_orders={SYMBOL: {"qty": 1000, "available": 1000,
                              "t_qty": 1000, "cost": 90.0}},
    manual_position={}, _fills_done=set(), rejected_order_count=0,
    _pending_recon={})
market_ctx = SimpleNamespace(last_index_regime="range")

with mock.patch.object(executor, "_latest_sent_ma", lambda: None), \
        mock.patch.object(hooks, "fetch_10am_bars",
                          return_value=(copy.deepcopy(BARS), dict(DATA_STATUS))) as fetch, \
        mock.patch.object(hooks, "_board_buy_candidates",
                          side_effect=lambda context, codes, now: {
                              "allowed": list(codes), "blocked": [], "unavailable": []}):
    initial_placed = hooks.try_buy(rt, market_ctx, _at("10:00"))
    initial_state = _read_json(BOOK / ("day_state_%s.json" % DATE))

    partial_order = {
        "symbol": SYMBOL, "status": 2, "side": 2, "volume": 1000,
        "filled_volume": 400, "filled_vwap": 100.0, "filled_commission": 4.0,
        "id": ORDER_ID, "price": 100.0, "ord_rej_reason_detail": ""}
    GM.on_order_status(ctx, partial_order)
    partial_book = _read_json(BOOK / "positions.json")
    partial_sell = _read_json(BOOK / ("sells_morning_%s.json" % DATE))["sells"][0]
    partial_cash = _read_json(BOOK / ("day_state_%s.json" % DATE))["morning_cash"]
    partial_journal = _journal()[-1]
    partial_generic_fills = [e for e in _bridge_events() if e.get("event") == "fill"]
    partial_fills_done = len(ctx._fills_done)
    partial_host_qty = ctx.executed_orders[SYMBOL]["qty"]

    # 400×100−4=39996 已变成真实 available；固定快照接力只允许这一笔 BUY。
    gw.cash = BASELINE + 39996.0
    first_relay_placed = hooks.try_cash_relay(rt, market_ctx, _at("10:01"), DATE)
    first_relay_buy_count = len(gw.placed)
    first_relay_state = _read_json(BOOK / ("day_state_%s.json" % DATE))["cash_relay"]

    # 全成回报仍携带累计 1000，不应重复扣掉先前 400；最终累计费用覆盖为 9。
    ctx.now = datetime(2026, 12, 3, 10, 1, 30)
    full_order = dict(partial_order, status=3, filled_volume=1000,
                      filled_commission=9.0)
    GM.on_order_status(ctx, full_order)
    full_book = _read_json(BOOK / "positions.json")
    full_sell = _read_json(BOOK / ("sells_morning_%s.json" % DATE))["sells"][0]
    full_cash = _read_json(BOOK / ("day_state_%s.json" % DATE))["morning_cash"]
    full_journal = _journal()[-1]
    full_generic_fills = [e for e in _bridge_events() if e.get("event") == "fill"]
    full_fills_done = len(ctx._fills_done)
    full_host_qty = ctx.executed_orders[SYMBOL]["qty"]

    # 后续真实全成回款到账，也不允许接力重买；固定快照只取过一次。
    gw.cash = BASELINE + 99991.0
    second_relay_placed = hooks.try_cash_relay(rt, market_ctx, _at("10:02"), DATE)
    second_relay_buy_count = len(gw.placed)
    fetch_calls = int(fetch.call_count)

# 池外/手工卖单的 status=2 必须被孤儿闸拦下，OSC 文件树逐字节不变。
orphan_before = _book_tree_bytes()
orphan_order = {
    "symbol": "SHSE.600999", "status": 2, "side": 2, "volume": 100,
    "filled_volume": 40, "filled_vwap": 20.0, "filled_commission": 1.0,
    "id": "manual-orphan-partial", "price": 20.0, "ord_rej_reason_detail": ""}
GM.on_order_status(ctx, orphan_order)
orphan_after = _book_tree_bytes()
all_events = _bridge_events()
orphan_risks = [e for e in all_events
                if e.get("event") == "risk" and e.get("code") == "600999"]
final_generic_fills = [e for e in all_events if e.get("event") == "fill"]

closed = (full_book.get("closed") or {}).get(SELL_CODE) or {}
checks = {
    "initial_waiting_fixed_snapshot": (
        initial_placed == 0 and initial_state["cash_relay"]["status"] == "waiting"
        and initial_state["cash_relay"]["bars"] == BARS),
    "partial_only_reduces_400": (
        int(partial_book["open"][SELL_CODE]["qty"]) == 600
        and partial_journal.get("action") == "sell_reduced"
        and int(partial_journal.get("qty") or 0) == 400),
    "partial_cash_and_fee": (
        partial_sell.get("filled_qty") == 400
        and partial_sell.get("fee_actual") == 4.0
        and partial_cash.get("confirmed_net_proceeds") == 39996.0),
    "partial_has_no_generic_ledger": (
        partial_generic_fills == [] and partial_fills_done == 0
        and partial_host_qty == 1000),
    "first_relay_buys_exactly_once": (
        first_relay_placed == 1 and first_relay_buy_count == 1
        and first_relay_state.get("status") == "done"),
    "full_only_reduces_remaining_600": (
        SELL_CODE not in (full_book.get("open") or {})
        and full_journal.get("action") == "sell_closed"
        and int(full_journal.get("qty") or 0) == 600
        and int(closed.get("exit_qty") or 0) == 600),
    "full_cumulative_fee_and_net_proceeds": (
        full_sell.get("status") == "filled_by_event"
        and full_sell.get("filled_qty") == 1000
        and full_sell.get("fee_actual") == 9.0
        and full_cash.get("confirmed_net_proceeds") == 99991.0),
    "full_generic_ledger_exactly_once": (
        len(full_generic_fills) == 1 and full_fills_done == 1 and full_host_qty == 0),
    "relay_remains_idempotent_after_full": (
        second_relay_placed == 0 and second_relay_buy_count == 1 and fetch_calls == 1),
    "orphan_partial_never_touches_osc": (
        orphan_before == orphan_after and len(final_generic_fills) == 1
        and len(ctx._fills_done) == 1 and len(orphan_risks) == 1),
}
result = {
    "ok": all(checks.values()), "checks": checks,
    "initial": {"placed": initial_placed, "cash_relay": initial_state["cash_relay"]},
    "partial": {"position_qty": 600, "cash": partial_cash,
                "journal": partial_journal, "generic_fill_count": len(partial_generic_fills),
                "fills_done": partial_fills_done, "host_qty": partial_host_qty},
    "first_relay": {"placed": first_relay_placed, "buy_count": first_relay_buy_count,
                    "state": first_relay_state},
    "full": {"sell": full_sell, "cash": full_cash, "journal": full_journal,
             "closed_exit_qty": closed.get("exit_qty"),
             "generic_fill_count": len(full_generic_fills),
             "fills_done": full_fills_done, "host_qty": full_host_qty},
    "second_relay": {"placed": second_relay_placed, "buy_count": second_relay_buy_count},
    "orphan": {"osc_unchanged": orphan_before == orphan_after,
               "risk_count": len(orphan_risks),
               "generic_fill_count": len(final_generic_fills)},
    "fetch_calls": fetch_calls,
    "production_access": "none; offline mocks and temporary directories only",
}

GM._audit_close()
print("RESULT " + json.dumps(result, ensure_ascii=False))
shutil.rmtree(TMP, ignore_errors=True)
if not result["ok"]:
    raise SystemExit(1)
