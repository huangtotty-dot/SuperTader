# -*- coding: utf-8 -*-
"""候选㊾：早盘卖单异步成交后的真实现金/固定 10:00 快照接力。

所有账户行为均为 mock，所有账本与留痕均落在 TemporaryDirectory；不访问柜台、
飞书或网络。重点不是“等待后一定买”，而是“未确认绝不用预期回款，确认后也不重取
更晚行情、不重复 BUY”。
"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]
_AUTO = _ROOT / "execution" / "auto"
for _p in (str(_ROOT), str(_AUTO)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import executor, fillbackfill, hooks       # noqa: E402
from tests.phase3.test_osc_backfill_shift import FakeGateway        # noqa: E402

DATE = "2026-12-03"
SELL_CODE = "605198"
CODES = ["600001", "600002", "600003"]
BASELINE = 5456.53
CANDIDATES = {c: {"prev_close": 9.5, "ma20": 10.0,
                  "board": "半导体", "name": "测试%s" % c[-2:]} for c in CODES}
BARS = {c: {"open": 10.0, "high": 10.0, "low": 9.5, "close": 10.0,
            "volume": 1000.0, "amount": 9800.0} for c in CODES}
DATA_STATUS = {"attempts": 1, "retry_rounds": 0, "incomplete": [],
               "had_failure": False, "valid": CODES, "invalid": {},
               "duplicates": [], "row_errors": [], "requested_count": 3,
               "valid_count": 3, "source": "fixed_mock_10am"}


def _at(hhmm):
    return dt.datetime.strptime("%s %s" % (DATE, hhmm), "%Y-%m-%d %H:%M")


class AccountGateway(FakeGateway):
    """显式账户快照桩；失败绝不回退成真实 0。"""

    def __init__(self, cash, fail=False):
        super().__init__(cash=cash, place_status="submitted")
        self.fail = fail
        self.snapshot_reads = 0

    def get_cash_snapshot(self):
        self.snapshot_reads += 1
        if self.fail:
            return {"ok": False, "error": "mock account unavailable"}
        return {"ok": True, "available": self.cash, "source": "mock_account"}

    def get_cash(self):
        raise AssertionError("生产契约必须走显式 get_cash_snapshot")


class FakeRT:
    def __init__(self, book_dir, gateway, **params):
        self.book_dir = str(book_dir)
        self.gw = gateway
        self.p = {"osc_enabled": True, "osc_sell_enabled": True,
                  "osc_pack_v2": "1", "osc_top_n": 1,
                  "osc_single_budget": 50000.0, "osc_daily_budget": 100000.0,
                  "osc_cash_headroom": 0.95, "osc_order_poll_rounds": 0,
                  "osc_order_poll_sleep_sec": 0.0,
                  "osc_cash_recovery_poll_rounds": 1,
                  "osc_cash_recovery_poll_sleep_sec": 0.0,
                  "osc_backfill_enabled": False,
                  "osc_backfill_deadline_hhmm": 1020,
                  **params}
        self.logs, self.audits, self.risks = [], [], []
        self.kill = False

    def param(self, key, default=None):
        return self.p.get(key, default)

    def gateway(self, context):
        return self.gw

    def is_live(self, context):
        return True

    def kill_switch(self):
        return self.kill

    def log(self, *args):
        self.logs.append(" ".join(str(a) for a in args))

    def audit(self, rec):
        self.audits.append(copy.deepcopy(rec))

    def risk(self, *args, **kwargs):
        self.risks.append((args, kwargs))

    def code_to_gm(self, code):
        return "SHSE." + code


def _write_json(book_dir, name, payload):
    with open(os.path.join(book_dir, name), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)


def _read_state(book_dir):
    with open(os.path.join(book_dir, "day_state_%s.json" % DATE), encoding="utf-8") as f:
        return json.load(f)


def _read_fills(book_dir):
    with open(os.path.join(book_dir, "fills_%s.json" % DATE), encoding="utf-8") as f:
        return json.load(f)


class TestOscCashRelay(unittest.TestCase):
    def setUp(self):
        self._temp_patch = mock.patch.object(executor, "_latest_sent_ma", lambda: None)
        self._temp_patch.start()
        hooks.reset_day(DATE)

    def tearDown(self):
        self._temp_patch.stop()
        hooks.reset_day(None)

    def _world(self, td, status="submitted", filled=0, price=100.0,
               baseline=BASELINE, available=BASELINE, gateway=None, priced=True):
        gw = gateway or FakeGateway(cash=available, place_status="submitted")
        rt = FakeRT(td, gw)
        confirmed = bool(filled and priced and status != "rejected")
        proceeds = filled * price if confirmed else 0.0
        target = baseline + proceeds if baseline is not None and proceeds > 0 else None
        awaiting = ([SELL_CODE] if status in ("submitted", "partial")
                    or (filled > 0 and not priced) else [])
        hooks.reset_day(DATE)
        hooks._STATE.update(prepare=True, morning=True, candidates=copy.deepcopy(CANDIDATES),
                            prescreen_meta={"universe": "mock", "board_top_n": 5})
        hooks._STATE["morning_cash"] = {
            "version": 1, "date": DATE, "baseline_captured": True,
            "baseline_available": baseline, "execution_started": True,
            "confirmed_net_proceeds": proceeds, "target_available": target,
            "awaiting_codes": awaiting, "terminal_codes": []}
        hooks.save_day_state(rt, DATE)
        _write_json(td, "sells_morning_%s.json" % DATE, {"date": DATE, "sells": [{
            "code": SELL_CODE, "order_id": "sell-1", "status": status,
            "qty_placed": 1000, "filled_qty": filled,
            "filled_price": price if confirmed else None,
            "fee_actual": 0.0 if confirmed else None, "reason": "pop"}]})
        _write_json(td, "positions.json", {"updated_at": "", "open": {
            SELL_CODE: {"qty": 1000, "entry_price": 90.0,
                        "entry_date": "2026-12-02", "days_held": 0}}})
        return rt, gw

    def _initial(self, rt, hhmm="10:00"):
        with mock.patch.object(hooks, "fetch_10am_bars",
                               return_value=(copy.deepcopy(BARS), dict(DATA_STATUS))) as fetch, \
                mock.patch.object(hooks, "_board_buy_candidates",
                                  side_effect=lambda ctx, codes, now: {
                                      "allowed": list(codes), "blocked": [],
                                      "unavailable": []}):
            placed = hooks.try_buy(rt, SimpleNamespace(last_index_regime="range"), _at(hhmm))
        return placed, fetch

    def _fill(self, rt, qty=1000, when="10:00:30"):
        return fillbackfill.apply_fill(rt.book_dir, {
            "time": "%s %s" % (DATE, when), "code": SELL_CODE, "side": "SELL",
            "qty": qty, "price": 100.0, "fee": 0.0, "order_id": "sell-1"},
            log=lambda *_: None)

    def test_unpriced_full_fill_late_vwap_updates_target_then_relays(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td, status="filled", filled=1000, priced=False)
            placed, fetch = self._initial(rt)
            self.assertEqual(placed, 0)
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "waiting")
            self.assertIsNone(_read_state(td)["morning_cash"]["target_available"])

            # 数量已全成但价格缺失时，带真实 VWAP 的后续 fill 仍须补价并生成目标。
            self._fill(rt)
            with open(os.path.join(td, "sells_morning_%s.json" % DATE),
                      encoding="utf-8") as f:
                sell = json.load(f)["sells"][0]
            self.assertEqual(sell["filled_price"], 100.0)
            self.assertEqual(sell["fee_actual"], 0.0)
            cash = _read_state(td)["morning_cash"]
            self.assertEqual(cash["confirmed_net_proceeds"], 100000.0)
            self.assertEqual(cash["target_available"], BASELINE + 100000.0)
            self.assertEqual(cash["unpriced_fill_codes"], [])

            gw.cash = BASELINE + 100000.0
            placed = hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE)
            self.assertEqual(placed, 1)
            self.assertEqual(len(gw.placed), 1)
            self.assertEqual(fetch.call_count, 1, "补价接力仍只能使用固定 10:00 快照")
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "done")

    def test_early_confirmed_fill_uses_real_cash_immediately(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td, status="filled_by_event", filled=1000,
                                 available=BASELINE + 100000.0)
            placed, fetch = self._initial(rt)
            self.assertEqual(placed, 1)
            self.assertEqual(len(gw.placed), 1)
            self.assertEqual(fetch.call_count, 1)
            state = _read_state(td)
            self.assertEqual(state["cash_relay"]["status"], "done")
            fills = _read_fills(td)
            self.assertEqual(fills["summary"]["cash_before"], BASELINE + 100000.0)
            self.assertTrue(fills["summary"]["cash_target_confirmed"])

    def test_late_fill_next_bar_reuses_fixed_snapshot_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            placed, fetch = self._initial(rt)
            self.assertEqual(placed, 0)
            self.assertEqual(gw.placed, [])
            state = _read_state(td)
            self.assertEqual(state["cash_relay"]["status"], "waiting")
            self.assertEqual(state["cash_relay"]["bars"], BARS)
            decision_fp = os.path.join(td, "decision_%s.json" % DATE)
            with open(decision_fp, "rb") as f:
                decision_before = f.read()

            # 同一根 bar 空转不得再进执行器；真实 fill 后目标才生成。
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:00"), DATE), 0)
            self._fill(rt)
            self._fill(rt)  # 完全相同的异步事件重放
            gw.cash = BASELINE + 100000.0
            cash = _read_state(td)["morning_cash"]
            self.assertEqual(cash["confirmed_net_proceeds"], 100000.0)
            self.assertEqual(cash["target_available"], BASELINE + 100000.0)
            placed = hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE)
            self.assertEqual(placed, 1)
            self.assertEqual(len(gw.placed), 1)
            self.assertEqual(fetch.call_count, 1, "接力不得重新取 10:01 行情")
            with open(decision_fp, "rb") as f:
                self.assertEqual(f.read(), decision_before, "接力不得改写首次决策证据")
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE), 0)
            self.assertEqual(len(gw.placed), 1)

    def test_partial_fill_targets_only_confirmed_quantity(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            self._initial(rt)
            self._fill(rt, qty=500)
            state = _read_state(td)
            cash = state["morning_cash"]
            self.assertEqual(cash["confirmed_net_proceeds"], 50000.0)
            self.assertEqual(cash["target_available"], BASELINE + 50000.0)
            self.assertEqual(cash["awaiting_codes"], [SELL_CODE])
            gw.cash = BASELINE + 50000.0
            placed = hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE)
            self.assertEqual(placed, 1)
            fills = _read_fills(td)
            self.assertEqual(fills["summary"]["cash_before"], BASELINE + 50000.0)

    def test_waiting_restart_recovers_from_disk_without_new_market_data(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            _, fetch = self._initial(rt)
            self._fill(rt)
            gw.cash = BASELINE + 100000.0
            hooks.reset_day(DATE)  # 模拟进程重启，只保留磁盘
            hooks._STATE["prepare"] = True
            with mock.patch.object(hooks, "fetch_10am_bars") as later_fetch:
                hooks.on_bar(rt, SimpleNamespace(last_index_regime="range"),
                             _at("10:01"), DATE, _at("10:01").time())
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(later_fetch.call_count, 0)
            self.assertEqual(len(gw.placed), 1)
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "done")

    def test_executing_restart_blocks_and_never_calls_buy_again(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            self._initial(rt)
            state = _read_state(td)
            state["buy_done"] = False
            state["cash_relay"]["status"] = "executing"
            _write_json(td, "day_state_%s.json" % DATE, state)
            hooks.reset_day(DATE)
            hooks._STATE["prepare"] = True
            with mock.patch.object(hooks, "try_buy") as initial_buy, \
                    mock.patch.object(executor, "run_buy_exec") as relay_buy:
                hooks.on_bar(rt, SimpleNamespace(last_index_regime="range"),
                             _at("10:01"), DATE, _at("10:01").time())
            self.assertEqual(initial_buy.call_count, 0)
            self.assertEqual(relay_buy.call_count, 0)
            self.assertEqual(gw.placed, [])
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "blocked")
            self.assertEqual(_read_state(td)["cash_relay"]["reason"],
                             "restart_during_execution")
            self.assertTrue(any("restart_during_execution" in str(r) for r in rt.risks))

    def test_deadline_is_inclusive_and_expires_without_buy(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            self._initial(rt)
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:19"), DATE), 0)
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "waiting")
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:20"), DATE), 0)
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "expired")
            self.assertEqual(gw.placed, [])

    def test_zero_fill_reject_becomes_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td)
            self._initial(rt)
            fillbackfill.apply_reject(rt.book_dir, {
                "time": "%s 10:00:40" % DATE, "code": SELL_CODE, "side": "SELL",
                "qty": 1000, "filled_qty": 0, "status": 4,
                "order_id": "sell-1", "rej_detail": "mock reject"}, log=lambda *_: None)
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE), 0)
            state = _read_state(td)
            self.assertEqual(state["cash_relay"]["status"], "blocked")
            self.assertEqual(state["cash_relay"]["reason"],
                             "morning_sell_terminal_without_fill")
            self.assertEqual(gw.placed, [])

    def test_account_read_failure_never_places_order(self):
        with tempfile.TemporaryDirectory() as td:
            gw = AccountGateway(BASELINE + 100000.0, fail=True)
            rt, _ = self._world(td, status="filled_by_event", filled=1000,
                                available=BASELINE + 100000.0, gateway=gw)
            placed, _ = self._initial(rt)
            self.assertEqual(placed, 0)
            self.assertEqual(gw.placed, [])
            fills = _read_fills(td)
            self.assertEqual(fills["summary"]["skip_reason"], "cash_read_failed")
            self.assertFalse(fills["summary"]["cash_target_confirmed"])

    def test_fill_without_valid_baseline_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td, status="filled_by_event", filled=1000,
                                 baseline=None, available=BASELINE + 100000.0)
            self._initial(rt)
            self.assertEqual(hooks.try_cash_relay(
                rt, SimpleNamespace(last_index_regime="range"), _at("10:01"), DATE), 0)
            self.assertEqual(_read_state(td)["cash_relay"]["status"], "blocked")
            self.assertEqual(_read_state(td)["cash_relay"]["reason"],
                             "cash_target_unavailable")
            self.assertEqual(gw.placed, [])

    def test_daily_and_single_budget_caps_and_breach_audit_survive_relay(self):
        with tempfile.TemporaryDirectory() as td:
            rt, gw = self._world(td, status="filled_by_event", filled=1000,
                                 available=BASELINE + 100000.0)
            rt.p.update(osc_top_n=3, osc_single_budget=5000.0, osc_daily_budget=7000.0)
            self._initial(rt)
            notionals = [qty * limit for code, side, qty, limit in gw.placed]
            self.assertTrue(notionals)
            self.assertTrue(all(value <= 5000.0 + 1e-6 for value in notionals))
            self.assertLessEqual(sum(notionals), 7000.0 + 1e-6)
            fills = _read_fills(td)
            self.assertEqual(fills["summary"]["budget_bound_breaches"], [])

    def test_no_morning_coordination_reads_real_cash_once(self):
        with tempfile.TemporaryDirectory() as td:
            gw = AccountGateway(100000.0)
            rt = FakeRT(td, gw)
            hooks.reset_day(DATE)
            hooks._STATE.update(prepare=True, morning=True,
                                candidates=copy.deepcopy(CANDIDATES))
            placed, _ = self._initial(rt)
            self.assertEqual(placed, 1)
            self.assertEqual(gw.snapshot_reads, 1)
            self.assertEqual(_read_state(td)["cash_relay"], {})


class TestGmSellPartialCashRelayDriver(unittest.TestCase):
    """真 GM 回调 + 真 FB + 真账本：status=2→3 与固定快照接力。"""

    @classmethod
    def setUpClass(cls):
        import subprocess
        driver = _ROOT / "tests" / "phase3" / "gm_main_sell_partial_cash_relay_driver.py"
        env = dict(os.environ, SMOKE_ROOT=str(_ROOT), PYTHONIOENCODING="utf-8")
        env.pop("PYTHONPATH", None)
        proc = subprocess.run([sys.executable, str(driver)], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=120)
        line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")), None)
        if proc.returncode != 0 or line is None:
            raise AssertionError("SELL 部分成交现金接力驱动失败\nSTDOUT:\n%s\nSTDERR:\n%s"
                                 % (proc.stdout, proc.stderr))
        cls.result = json.loads(line[len("RESULT "):])

    def test_partial_and_full_apply_only_cumulative_delta(self):
        self.assertTrue(self.result["checks"]["partial_only_reduces_400"])
        self.assertTrue(self.result["checks"]["full_only_reduces_remaining_600"])
        self.assertEqual(self.result["partial"]["journal"]["qty"], 400)
        self.assertEqual(self.result["full"]["journal"]["qty"], 600)
        self.assertEqual(self.result["full"]["closed_exit_qty"], 600)
        self.assertEqual(self.result["full"]["sell"]["filled_qty"], 1000)

    def test_confirmed_cash_relays_once_and_final_fee_is_cumulative(self):
        self.assertEqual(self.result["initial"]["placed"], 0)
        self.assertEqual(self.result["initial"]["cash_relay"]["status"], "waiting")
        self.assertEqual(self.result["partial"]["cash"]["confirmed_net_proceeds"], 39996.0)
        self.assertEqual(self.result["first_relay"]["placed"], 1)
        self.assertEqual(self.result["first_relay"]["buy_count"], 1)
        self.assertEqual(self.result["full"]["cash"]["confirmed_net_proceeds"], 99991.0)
        self.assertEqual(self.result["full"]["sell"]["fee_actual"], 9.0)
        self.assertEqual(self.result["second_relay"], {"placed": 0, "buy_count": 1})
        self.assertEqual(self.result["fetch_calls"], 1)

    def test_generic_fill_and_fills_done_only_exist_on_full(self):
        self.assertEqual(self.result["partial"]["generic_fill_count"], 0)
        self.assertEqual(self.result["partial"]["fills_done"], 0)
        self.assertEqual(self.result["partial"]["host_qty"], 1000)
        self.assertEqual(self.result["full"]["generic_fill_count"], 1)
        self.assertEqual(self.result["full"]["fills_done"], 1)
        self.assertEqual(self.result["full"]["host_qty"], 0)

    def test_orphan_partial_never_touches_osc(self):
        self.assertTrue(self.result["checks"]["orphan_partial_never_touches_osc"])
        self.assertEqual(self.result["orphan"], {
            "osc_unchanged": True, "risk_count": 1, "generic_fill_count": 1})


if __name__ == "__main__":
    unittest.main(verbosity=2)
