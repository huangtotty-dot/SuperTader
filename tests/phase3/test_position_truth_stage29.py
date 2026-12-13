# -*- coding: utf-8 -*-
"""Stage29.2：跨日加仓持仓真源回归（全 tempfile/mocks，零网络、零下单）。

运行：python -m unittest tests.phase3.test_position_truth_stage29 -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]
_AUTO_DIR = _ROOT / "execution" / "auto"
sys.path.insert(0, str(_ROOT))
import scripts.equity_daily as ed  # noqa: E402


def _install_gm_stub():
    gm_pkg = types.ModuleType("gm")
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
        raise AssertionError("Stage29.2 测试不得触发真实 SDK")

    for name in ("order_volume", "get_instruments", "run"):
        setattr(gm_api, name, _no_sdk)
    gm_api.subscribe = lambda **kwargs: None
    gm_api.history_n = lambda **kwargs: []
    gm_api.history = lambda **kwargs: []
    gm_api.current = lambda *args, **kwargs: []
    gm_api.get_orders = lambda *args, **kwargs: []
    gm_pkg.api = gm_api
    return {"gm": gm_pkg, "gm.api": gm_api}


_GM = None
_SAVED_MODULES = {}
_SAVED_ENV = {}
_TMP_MODULE = None
_COLLIDE_TOPS = ("config", "utils", "gm_bridge", "analysis", "data", "runtime",
                 "signals", "framework", "oversold_gap_confirm")


def setUpModule():
    global _GM, _TMP_MODULE
    _TMP_MODULE = tempfile.TemporaryDirectory(prefix="stage29_module_")
    for key, value in (("SUPERTRADER_ROOT", str(_ROOT)),
                       ("GM_BRIDGE_DIR", _TMP_MODULE.name)):
        _SAVED_ENV[key] = os.environ.get(key)
        os.environ[key] = value
    for name, module in _install_gm_stub().items():
        _SAVED_MODULES[name] = sys.modules.get(name)
        sys.modules[name] = module
    for name in list(sys.modules):
        if name.split(".", 1)[0] in _COLLIDE_TOPS:
            _SAVED_MODULES[name] = sys.modules[name]
            del sys.modules[name]
    # 预载 GM 私有 config，避免仓根 config.py 单文件模块撞名。
    cfg_spec = importlib.util.spec_from_file_location(
        "config", str(_AUTO_DIR / "_gm" / "config" / "__init__.py"),
        submodule_search_locations=[str(_AUTO_DIR / "_gm" / "config")])
    cfg = importlib.util.module_from_spec(cfg_spec)
    sys.modules["config"] = cfg
    cfg_spec.loader.exec_module(cfg)
    if str(_AUTO_DIR) not in sys.path:
        sys.path.insert(0, str(_AUTO_DIR))
    spec = importlib.util.spec_from_file_location(
        "gm_main_position_truth_stage29", str(_AUTO_DIR / "gm_main.py"))
    _GM = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = _GM
    spec.loader.exec_module(_GM)
    try:
        import atexit
        atexit.unregister(_GM._gm_atexit_banner)
    except Exception:
        pass


def tearDownModule():
    global _GM
    if _GM is not None:
        _GM._audit_close()
    for name in list(sys.modules):
        if name.split(".", 1)[0] in _COLLIDE_TOPS and name not in _SAVED_MODULES:
            sys.modules.pop(name, None)
    for name, saved in _SAVED_MODULES.items():
        if saved is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = saved
    sys.modules.pop("gm_main_position_truth_stage29", None)
    for key, saved in _SAVED_ENV.items():
        if saved is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = saved
    try:
        sys.path.remove(str(_AUTO_DIR))
    except ValueError:
        pass
    if _TMP_MODULE is not None:
        _TMP_MODULE.cleanup()
    _GM = None


def _context(**overrides):
    ctx = types.SimpleNamespace(
        mode=_GM.MODE_LIVE, now="2026-12-11 10:01:02",
        executed_orders={}, manual_position={}, _fills_done=set(),
        rejected_order_count=0, _pending_recon={})
    for key, value in overrides.items():
        setattr(ctx, key, value)
    return ctx


def _order(side=1, qty=700, oid="stage29-fill"):
    return {"symbol": "SHSE.605299", "status": 3, "volume": qty, "side": side,
            "id": oid, "filled_vwap": 10.03, "filled_commission": 5.0,
            "price": 10.04, "ord_rej_reason_detail": ""}


class _FakeAccount:
    def __init__(self, full_result=None, full_error=None):
        self.full_result = full_result
        self.full_error = full_error
        self.calls = []

    def positions(self, **kwargs):
        self.calls.append(kwargs)
        if not kwargs:
            if self.full_error is not None:
                raise self.full_error
            return self.full_result
        return []  # degraded 逐票回退：成功空列表才是该票已知零仓


class TestStartupRecovery(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(_GM, "_sdk_call",
                          side_effect=lambda desc, fn, *a, **k: fn(*a, **k)).start()
        mock.patch.object(_GM, "_audit_write").start()

    def test_full_account_recovers_out_of_pool_with_available_cost_name(self):
        position = types.SimpleNamespace(symbol="SHSE.605299", volume=200,
                                         available=150, vwap=9.72, name="舒华体育")
        account = _FakeAccount(full_result=[position])
        ctx = _context(account=lambda: account)
        _GM._reconcile_positions_at_init(ctx)
        self.assertEqual(account.calls, [{}])  # 成功路径只做一次全账户查询
        expected = {"name": "舒华体育", "qty": 200, "available": 150,
                    "t_qty": 200, "cost": 9.72, "type": "stock", "pre_close": 9.72}
        self.assertEqual(ctx.executed_orders["SHSE.605299"], expected)
        self.assertEqual(ctx.manual_position["SHSE.605299"], expected)
        self.assertTrue(ctx._position_baseline_complete)
        self.assertEqual(ctx._position_baseline_status, "ok")

    def test_successful_empty_is_known_zero_not_query_failure(self):
        account = _FakeAccount(full_result=[])
        ctx = _context(account=lambda: account)
        _GM._reconcile_positions_at_init(ctx)
        self.assertEqual(ctx.executed_orders, {})
        self.assertTrue(ctx._position_baseline_complete)
        self.assertEqual(_GM._position_baseline_qty(ctx, "SHSE.605299"), 0)

    def test_full_failure_is_explicit_degraded_and_out_of_pool_unknown(self):
        account = _FakeAccount(full_error=RuntimeError("mock positions failure"))
        ctx = _context(account=lambda: account)
        _GM._reconcile_positions_at_init(ctx)
        self.assertFalse(ctx._position_baseline_complete)
        self.assertEqual(ctx._position_baseline_status, "degraded")
        self.assertEqual(len(account.calls), 1 + len(_GM.STOCKS))
        self.assertNotIn("SHSE.605299", ctx._position_baseline_symbols)
        self.assertIsNone(_GM._position_baseline_qty(ctx, "SHSE.605299"))

    def test_none_full_result_is_not_silent_empty_success(self):
        account = _FakeAccount(full_result=None)
        ctx = _context(account=lambda: account)
        _GM._reconcile_positions_at_init(ctx)
        self.assertEqual(ctx._position_baseline_status, "degraded")
        self.assertFalse(ctx._position_baseline_complete)


class TestFillPositionSource(unittest.TestCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        self.write_fill = mock.patch.object(_GM, "write_fill").start()
        mock.patch.object(_GM, "write_risk").start()
        mock.patch.object(_GM, "_audit_write").start()
        mock.patch.object(_GM, "_strategy_ordered_today", return_value=True).start()
        mock.patch.object(_GM, "_osc_fillbackfill", mock.MagicMock()).start()

    def test_cross_day_add_writes_200_plus_700_equals_900(self):
        symbol = "SHSE.605299"
        old = {"name": "舒华体育", "qty": 200, "available": 200, "t_qty": 200,
               "cost": 9.72, "type": "stock", "pre_close": 9.72}
        ctx = _context(executed_orders={symbol: dict(old)}, manual_position={symbol: dict(old)})
        _GM.on_order_status(ctx, _order())
        kwargs = self.write_fill.call_args.kwargs
        self.assertEqual(kwargs["pos_before"], 200)
        self.assertEqual(kwargs["pos_after"], 900)
        self.assertEqual(kwargs["pos_after_source"], "local_derived")
        self.assertEqual(ctx.executed_orders[symbol]["qty"], 900)

    def test_unknown_baseline_writes_null_and_does_not_fake_zero_ledger(self):
        ctx = _context()
        _GM.on_order_status(ctx, _order())
        kwargs = self.write_fill.call_args.kwargs
        self.assertIsNone(kwargs["pos_before"])
        self.assertIsNone(kwargs["pos_after"])
        self.assertEqual(kwargs["pos_after_source"], "unknown")
        self.assertNotIn("SHSE.605299", ctx.executed_orders)

    def test_known_zero_baseline_can_derive_first_buy(self):
        ctx = _context(_position_baseline_complete=True)
        _GM.on_order_status(ctx, _order())
        kwargs = self.write_fill.call_args.kwargs
        self.assertEqual((kwargs["pos_before"], kwargs["pos_after"]), (0, 700))
        self.assertEqual(kwargs["pos_after_source"], "local_derived")

    def test_sell_to_zero_preserves_local_derived_chain(self):
        symbol = "SHSE.605299"
        ctx = _context(executed_orders={symbol: {"qty": 700, "available": 700, "cost": 10.0}})
        _GM.on_order_status(ctx, _order(side=2, qty=700, oid="stage29-sell"))
        kwargs = self.write_fill.call_args.kwargs
        self.assertEqual((kwargs["pos_before"], kwargs["pos_after"]), (700, 0))
        self.assertEqual(ctx.executed_orders[symbol]["qty"], 0)


class TestWriterCompatibility(unittest.TestCase):
    def test_optional_source_fields_and_legacy_call(self):
        spec = importlib.util.spec_from_file_location(
            "stage29_writer", str(_AUTO_DIR / "_gm" / "gm_bridge" / "writer.py"))
        writer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(writer)
        with tempfile.TemporaryDirectory() as td:
            writer.BRIDGE_DIR = td
            writer.write_fill("2026-12-11 10:00:00", "605299", "BUY", 100, 10.0)
            writer.write_fill("2026-12-11 10:01:00", "605299", "BUY", 700, 10.03,
                              order_id="new", pos_before=200, pos_after=900,
                              pos_after_source="local_derived")
            # write_fill 的 events 文件按「当天」命名（_events_path 用 datetime.now()），
            # 与 time_str（成交时刻，可为历史回放时间）无关——测试不得硬编码日期。
            fp = os.path.join(td, f"events_{datetime.now().strftime('%Y%m%d')}.jsonl")
            with open(fp, encoding="utf-8") as f:
                old, new = [json.loads(line) for line in f]
        self.assertIsNone(old["pos_after_source"])
        self.assertIsNone(old["pos_before"])
        self.assertEqual((new["pos_before"], new["pos_after"]), (200, 900))
        self.assertEqual(new["pos_after_source"], "local_derived")


def _write_jsonl(fp, records):
    with open(fp, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _fill(code="605299", side="BUY", qty=100, before=0, after=100,
          oid="oid-1", time="2026-12-11 10:00:00", source="local_derived", price=10.24):
    rec = {"event": "fill", "code": code, "side": side, "qty": qty,
           "pos_before": before, "pos_after": after, "order_id": oid,
           "time": time, "price": price}
    if source is not None:
        rec["pos_after_source"] = source
    return rec


class TestEodPositionTruth(unittest.TestCase):
    def setUp(self):
        self._old_bridge = ed._BRIDGE_DIR
        self.tmp = tempfile.TemporaryDirectory(prefix="stage29_eod_")
        ed._BRIDGE_DIR = self.tmp.name
        self.addCleanup(self._restore)

    def _restore(self):
        ed._BRIDGE_DIR = self._old_bridge
        self.tmp.cleanup()

    def _events(self, day, records):
        fp = os.path.join(self.tmp.name, f"events_{day}.jsonl")
        _write_jsonl(fp, records)
        return fp

    def _heartbeat(self, date, rec):
        fp = os.path.join(self.tmp.name, f"heartbeat_{date}.jsonl")
        _write_jsonl(fp, [rec])
        return fp

    def _compute_mocked(self, date):
        with mock.patch.multiple(
                ed,
                force_refresh_index=mock.Mock(return_value=(None, "mock")),
                index_ret=mock.Mock(return_value=(0.0, "mock")),
                _eod_close=mock.Mock(return_value=(10.24, "cache")),
                find_prev_equity=mock.Mock(return_value=(None, None)),
                t0_realized=mock.Mock(return_value=(None, 0)),
                probe_addon=mock.Mock(return_value=(0.0, [], [])),
                _reject_unfreeze_cash=mock.Mock(return_value=(0.0, []))):
            return ed.compute(date)

    def test_real_shape_900_beats_700_and_preserves_2048_valuation(self):
        bad = _fill(qty=700, after=700, source=None, time="2026-12-11 10:01:02")
        bad.pop("pos_before")  # 12-11 真实旧事件形状：缺基数、缺 source，不得冒认真值
        ev_fp = self._events("20261211", [bad])
        hb_fp = self._heartbeat("2026-12-11", {
            "event": "heartbeat", "time": "2026-12-11 15:00:00", "cash": 0.0,
            "positions": {"SHSE.605299": {"qty": 900, "cost": 9.9611}}})
        before = (Path(ev_fp).read_bytes(), Path(hb_fp).read_bytes())
        out = self._compute_mocked("2026-12-11")
        after = (Path(ev_fp).read_bytes(), Path(hb_fp).read_bytes())
        self.assertEqual(out["market_value"], 900 * 10.24)
        self.assertEqual(out["equity"], 900 * 10.24)
        self.assertEqual(900 * 10.24 - 700 * 10.24, 2048.0)
        self.assertIn("fill_pos_after_discontinuous", out["source"])
        self.assertEqual(before, after)  # 输入历史/心跳文件只读，测试也不改数字

    def test_same_day_multiple_continuous_fills_fill_missing_heartbeat(self):
        self._events("20261211", [
            _fill(qty=100, before=0, after=100, oid="a", time="2026-12-11 10:00:00"),
            _fill(qty=150, before=100, after=250, oid="b", time="2026-12-11 10:01:00"),
        ])
        pos = {}
        notes, _ = ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 250)
        self.assertFalse(any("discontinuous" in n for n in notes))

    def test_continuous_sell_to_zero_when_heartbeat_missing(self):
        self._events("20261211", [
            _fill(qty=100, before=0, after=100, oid="buy", time="2026-12-11 10:00:00"),
            _fill(side="SELL", qty=100, before=100, after=0, oid="sell",
                  time="2026-12-11 11:00:00"),
        ])
        pos = {}
        ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos, {})

    def test_duplicate_order_event_applied_once(self):
        event = _fill(oid="same", qty=100, before=0, after=100)
        self._events("20261211", [event, dict(event)])
        pos = {}
        ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 100)

    def test_different_order_ids_same_price_qty_are_not_deduped(self):
        self._events("20261211", [
            _fill(oid="a", qty=100, before=0, after=100, time="2026-12-11 10:00:00"),
            _fill(oid="b", qty=100, before=100, after=200, time="2026-12-11 10:01:00"),
        ])
        pos = {}
        ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 200)

    def test_late_old_absolute_event_cannot_roll_back_new_chain(self):
        self._events("20261210", [
            _fill(before=None, after=200, source="gm_absolute", oid="base",
                  time="2026-12-10 10:00:00")])
        self._events("20261211", [
            _fill(qty=700, before=200, after=900, oid="new",
                  time="2026-12-11 10:00:00"),
            _fill(before=None, after=200, source="gm_absolute", oid="late-old",
                  time="2026-12-10 11:00:00"),
        ])
        pos = {}
        notes, _ = ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 900)
        self.assertTrue(any("fill_stale_event_ignored" in n for n in notes))

    def test_discontinuous_fill_never_overwrites_heartbeat(self):
        self._events("20261211", [
            _fill(qty=700, before=100, after=700, oid="broken")])
        pos = {"SHSE.605299": {"qty": 900, "cost": 9.96}}
        notes, name = ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 900)
        self.assertIsNone(name)
        self.assertTrue(any("fill_pos_after_discontinuous" in n for n in notes))

    def test_even_internally_valid_local_fill_respects_heartbeat_qty(self):
        self._events("20261211", [
            _fill(qty=700, before=0, after=700, oid="zero-base")])
        pos = {"SHSE.605299": {"qty": 900, "cost": 9.96}}
        notes, name = ed._apply_fill_overlay("2026-12-11", pos)
        self.assertEqual(pos["SHSE.605299"]["qty"], 900)
        self.assertIsNone(name)
        self.assertTrue(any("heartbeat_qty_priority" in n for n in notes))

    def test_heartbeat_file_missing_fail_closed_even_with_absolute_fill(self):
        self._events("20261211", [
            _fill(before=None, after=900, source="gm_absolute")])
        out = self._compute_mocked("2026-12-11")
        self.assertIsNone(out["equity"])
        self.assertIsNone(out["market_value"])
        self.assertIn("fill_overlay_skipped=heartbeat_missing", out["source"])

    def test_heartbeat_positions_field_missing_skips_overlay_fail_closed(self):
        self._events("20261211", [
            _fill(before=None, after=900, source="gm_absolute")])
        self._heartbeat("2026-12-11", {"event": "heartbeat", "cash": 123.0})
        out = self._compute_mocked("2026-12-11")
        self.assertIsNone(out["equity"])
        self.assertIn("fill_overlay_skipped", out["source"])
        self.assertIn("positions缺失/非dict", out["source"])

    def test_empty_heartbeat_can_be_repaired_only_by_continuous_fill(self):
        self._events("20261211", [_fill(qty=100, before=0, after=100)])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 0.0, "positions": {}})
        out = self._compute_mocked("2026-12-11")
        self.assertEqual(out["market_value"], 1024.0)
        self.assertEqual(out["equity"], 1024.0)

    def test_unknown_baseline_blocks_later_stale_ledger_until_reconciled(self):
        symbol = "SHSE.605299"
        ctx = _context()
        with mock.patch.object(_GM, "write_fill") as write_fill, \
             mock.patch.object(_GM, "write_risk"), \
             mock.patch.object(_GM, "_audit_write"), \
             mock.patch.object(_GM, "_strategy_ordered_today", return_value=True), \
             mock.patch.object(_GM, "_osc_fillbackfill", mock.MagicMock()):
            _GM.on_order_status(ctx, _order(oid="unknown-first"))
            # 模拟别处迟到的旧台账写入：它不能把已明确的未知基线重新变成可信 700。
            ctx.executed_orders[symbol] = {"qty": 700, "available": 700, "cost": 10.0}
            _GM.on_order_status(ctx, _order(oid="unknown-second"))
            kwargs = write_fill.call_args.kwargs
        self.assertIsNone(kwargs["pos_before"])
        self.assertIsNone(kwargs["pos_after"])
        self.assertEqual(kwargs["pos_after_source"], "unknown")
        self.assertEqual(ctx.executed_orders[symbol]["qty"], 700)

    def test_gm_snapshot_reanchor_clears_sticky_unknown_baseline(self):
        symbol = "SHSE.605299"
        ctx = _context(_position_baseline_unknown_symbols={symbol})
        with mock.patch.object(_GM, "_audit_write"):
            _GM._store_recovered_position(ctx, symbol, {
                "name": "舒华体育", "qty": 900, "available": 200,
                "t_qty": 900, "cost": 9.9611, "type": "stock", "pre_close": 9.9611})
        self.assertEqual(_GM._position_baseline_qty(ctx, symbol), 900)
        self.assertNotIn(symbol, ctx._position_baseline_unknown_symbols)

    def test_fresh_heartbeat_beats_older_gm_absolute_fill(self):
        self._events("20261211", [
            _fill(before=None, after=700, source="gm_absolute",
                  time="2026-12-11 10:01:02")])
        pos = {"SHSE.605299": {"qty": 900, "cost": 9.9611}}
        hb_at = ed._overlay_fill_time({"time": "2026-12-11 15:00:00"})
        notes, name = ed._apply_fill_overlay("2026-12-11", pos, heartbeat_at=hb_at)
        self.assertEqual(pos["SHSE.605299"]["qty"], 900)
        self.assertIsNone(name)
        self.assertTrue(any("heartbeat_qty_priority" in n for n in notes))

    def test_later_gm_absolute_can_revalue_stale_heartbeat(self):
        self._events("20261211", [
            _fill(before=None, after=900, source="gm_absolute",
                  time="2026-12-11 15:00:01")])
        pos = {"SHSE.605299": {"qty": 700, "cost": 10.0}}
        hb_at = ed._overlay_fill_time({"time": "2026-12-11 15:00:00"})
        notes, name = ed._apply_fill_overlay("2026-12-11", pos, heartbeat_at=hb_at)
        self.assertEqual(pos["SHSE.605299"]["qty"], 900)
        self.assertEqual(name, "events_20261211.jsonl")

    def test_empty_heartbeat_with_broken_fill_is_not_proven_cash_only(self):
        self._events("20261211", [
            _fill(qty=700, before=100, after=700, oid="broken-empty")])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 123.0, "positions": {}})
        out = self._compute_mocked("2026-12-11")
        self.assertIsNone(out["equity"])
        self.assertIsNone(out["market_value"])
        self.assertEqual(out["data_status"], "position_truth_unavailable")
        self.assertIn("605299", out["unresolved_positions"])

    def test_broken_missing_symbol_invalidates_whole_account_valuation(self):
        self._events("20261211", [
            _fill(qty=700, before=100, after=700, oid="broken-other")])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 0.0,
            "positions": {"SHSE.600000": {"qty": 100, "cost": 9.0}}})
        out = self._compute_mocked("2026-12-11")
        self.assertIsNone(out["equity"])
        self.assertIsNone(out["market_value"])
        self.assertEqual(out["partial_market_value"], 1024.0)
        self.assertEqual(out["data_status"], "position_truth_unavailable")
        self.assertIn("605299", out["unresolved_positions"])

    def test_stale_historical_broken_fill_does_not_invalidate(self):
        """12-11 事故根修：历史断链（最后一次 fill 早于当日）不得永久污染当日净值。"""
        old = _fill(qty=100, before=0, after=100, time="2026-12-10 10:00:00", source=None)
        old.pop("pos_before")  # 旧格式：缺 source、缺基数
        self._events("20261210", [old])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 0.0,
            "positions": {"SHSE.600000": {"qty": 100, "cost": 9.0}}})
        out = self._compute_mocked("2026-12-11")
        self.assertEqual(out["data_status"], "complete")
        self.assertEqual(out["market_value"], 100 * 10.24)
        self.assertEqual(out["unresolved_positions"], [])

    def test_same_day_sell_to_zero_broken_fill_is_consistent_clear(self):
        """12-11 事故根修：当天 SELL 到 0 的断链与 heartbeat 清仓一致，不判未决。"""
        sell = _fill(code="000681", side="SELL", qty=6300, before=0, after=0,
                     time="2026-12-11 14:50:00", source=None)
        sell.pop("pos_before")  # 旧格式：缺 source、缺基数（pos_after=0 本地推导）
        self._events("20261211", [sell])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 0.0,
            "positions": {"SHSE.600000": {"qty": 100, "cost": 9.0}}})
        out = self._compute_mocked("2026-12-11")
        self.assertEqual(out["data_status"], "complete")
        self.assertEqual(out["market_value"], 100 * 10.24)
        self.assertEqual(out["unresolved_positions"], [])

    def test_same_day_buy_broken_fill_still_invalidates(self):
        """对照：当天 BUY 断链（heartbeat 漏报）仍须 fail-closed（隐藏持仓风险）。"""
        buy = _fill(qty=700, before=0, after=700, time="2026-12-11 10:00:00", source=None)
        buy.pop("pos_before")
        self._events("20261211", [buy])
        self._heartbeat("2026-12-11", {
            "event": "heartbeat", "cash": 0.0,
            "positions": {"SHSE.600000": {"qty": 100, "cost": 9.0}}})
        out = self._compute_mocked("2026-12-11")
        self.assertIsNone(out["equity"])
        self.assertEqual(out["data_status"], "position_truth_unavailable")
        self.assertIn("605299", out["unresolved_positions"])


if __name__ == "__main__":
    unittest.main()
