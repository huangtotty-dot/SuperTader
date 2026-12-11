# -*- coding: utf-8 -*-
"""Stage 29.3 定向离线验收：所有输出在 tempfile，不触柜台、生产账本或 webhook。"""
import copy
import datetime as dt
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / "execution" / "auto"
BRIDGE = ROOT / "execution" / "auto" / "_gm" / "gm_bridge"
for path in (str(ROOT), str(AUTO), str(BRIDGE)):
    if path not in sys.path:
        sys.path.insert(0, path)

from core import osc_exit_shadow as shadow
from oversold_gap_confirm import backfill, executor, hooks, regime_sidecar
from scripts import osc_decision_regime
from tests.phase3.regime_fixtures import valid_regime_ctx
import watcher

DATE = "2026-12-10"
NOW = dt.datetime(2026, 12, 10, 10, 8)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def probe(root, phase="final", rows=None):
    path = Path(root) / "t_io" / "state" / "weak_strong_book" / (
        "preplace_probe_%s.json" % DATE)
    write_json(path, {"date": DATE, "phase": phase,
                      "rows": [] if rows is None else rows})
    return path


class TestShadowRefresh(unittest.TestCase):
    def test_missing_nonfinal_bad_price_and_empty_positions_are_distinct(self):
        with tempfile.TemporaryDirectory(prefix="stage29_shadow_") as td:
            risks = []
            missing = shadow.safe_refresh_window(
                DATE, root=td, risk=lambda kind, detail: risks.append(kind))
            self.assertEqual(missing["target"]["status"], "probe_missing")
            self.assertFalse(missing["completed"])

            probe(td, phase="plan")
            nonfinal = shadow.safe_refresh_window(DATE, root=td)
            self.assertEqual(nonfinal["target"]["status"], "probe_not_final")

            probe(td, rows=[{"code": "600001", "entry_date": "2026-12-09",
                             "entry_price": None, "qty": 100}])
            bad = shadow.safe_refresh_window(DATE, root=td)
            self.assertEqual(bad["target"]["status"], "price_missing")
            self.assertFalse((Path(td) / "t_io" / "validation" /
                              "osc_exit_high" / "shadow" / (DATE + ".json")).exists())

            probe(td, rows=[])
            empty = shadow.safe_refresh_window(DATE, root=td)
            self.assertTrue(empty["completed"])
            self.assertEqual(empty["target"]["status"], "no_positions")
            self.assertTrue(read_json(empty["audit_path"])["completed"])
            self.assertIn("probe_missing", risks)

    def test_verified_refresh_readback_and_standard_missing_alert(self):
        with tempfile.TemporaryDirectory(prefix="stage29_shadow_") as td:
            probe(td, rows=[{"code": "600001", "entry_date": "2026-12-09",
                             "entry_price": 10.0, "px_10am_ref": 10.2,
                             "bar_high_to_10": 10.3, "qty": 100}])
            write_json(Path(td) / "t_io" / "state" / "weak_strong_book" / "positions.json",
                       {"open": {}, "closed": {}})
            write_json(Path(td) / "t_io" / "cache" / "daily_kline" / "600001.json",
                       {"rows": [{"date": DATE, "close": 10.1}]})
            report = shadow.safe_refresh_window(DATE, root=td, trigger="natural_bar")
            self.assertTrue(report["completed"])
            self.assertEqual(report["trigger"], "natural_bar")
            payload_path = Path(td) / "t_io" / "validation" / "osc_exit_high" / "shadow" / (
                DATE + ".json")
            saved = read_json(payload_path)
            self.assertEqual(shadow._verify_built_shadow(
                DATE, saved, td, str(payload_path.parent)), "ok")
            saved["generated_at"] = "stale"
            self.assertEqual(shadow._verify_built_shadow(
                DATE, saved, td, str(payload_path.parent)), "osc_exit_shadow_missing")

            risks = []
            with mock.patch.object(shadow, "refresh_window", return_value={"date_status": {}}):
                absent = shadow.safe_refresh_window(
                    DATE, root=td, trigger="eod_audit",
                    risk=lambda kind, detail: risks.append((kind, detail)))
            self.assertEqual(absent["target"]["status"], "osc_exit_shadow_missing")
            self.assertEqual(absent["trigger"], "eod_audit")
            self.assertEqual(risks[0][0], "osc_exit_shadow_missing")

    def test_nonnatural_refreshes_never_write_natural_sample_directory(self):
        with tempfile.TemporaryDirectory(prefix="stage29_shadow_isolation_") as td:
            probe(td, rows=[])
            base = Path(td) / "t_io" / "validation" / "osc_exit_high"
            for trigger in ("init_backfill", "eod_audit"):
                report = shadow.safe_refresh_window(DATE, root=td, trigger=trigger)
                self.assertTrue(report["completed"])
                self.assertEqual(Path(report["out_dir"]), base / trigger)
                self.assertTrue((base / trigger / (DATE + ".json")).is_file())
                self.assertFalse((base / "shadow" / (DATE + ".json")).exists())
                self.assertFalse((base / "shadow" / "shadow_summary.json").exists())

            natural = shadow.safe_refresh_window(DATE, root=td, trigger="natural_bar")
            self.assertTrue(natural["completed"])
            self.assertEqual(Path(natural["out_dir"]), base / "shadow")
            self.assertTrue((base / "shadow" / (DATE + ".json")).is_file())
            self.assertTrue((base / "shadow" / "shadow_summary.json").is_file())

    def test_only_natural_trigger_sets_hook_completion(self):
        class RT:
            book_dir = ""
            risks = []
            audits = []
            def risk(self, *args, **kwargs):
                self.risks.append(args)
            def audit(self, rec):
                self.audits.append(rec)
            def log(self, *_args):
                pass
        rt = RT()
        calls = []

        def fake_refresh(today, **kwargs):
            calls.append(kwargs["trigger"])
            return {"completed": True, "ok": True, "trigger": kwargs["trigger"],
                    "target": {"status": "ok"}, "incident": "offline",
                    "audit_path": "temp-only"}
        with tempfile.TemporaryDirectory(prefix="stage29_hook_shadow_") as td, \
                mock.patch("core.osc_exit_shadow.safe_refresh_window", side_effect=fake_refresh):
            rt.book_dir = td
            for trigger in ("init_backfill", "eod_audit"):
                hooks.reset_day(DATE)
                report = hooks.run_exit_shadow_refresh(rt, DATE, trigger=trigger, root=td)
                self.assertTrue(report["completed"])
                self.assertFalse(hooks._STATE["exit_shadow"])
            hooks.reset_day(DATE)
            hooks.run_exit_shadow_refresh(rt, DATE, trigger="natural_bar", root=td)
            self.assertTrue(hooks._STATE["exit_shadow"])
        self.assertEqual(calls, ["init_backfill", "eod_audit", "natural_bar"])
        hooks.reset_day(DATE)


class Gateway:
    def __init__(self, cash):
        self.cash = float(cash)
        self.cancelled = []
        self.placed = []

    def get_cash_snapshot(self):
        return {"ok": True, "available": self.cash, "source": "offline_fixture",
                "snapshot_at": "2026-12-10 10:11:00"}

    def get_cash(self):
        return self.cash

    def get_positions(self):
        return {}

    def cancel_order(self, order_id, code):
        self.cancelled.append((order_id, code))
        return {"ok": True, "order_id": order_id, "message": ""}

    def poll_order(self, order_id, code):
        return {"order_id": order_id, "raw_status": 5, "status": "cancelled",
                "filled_qty": 0, "filled_price": None, "message": "offline"}

    def place_order(self, code, side, qty, price, execution_limit_price=None):
        limit = execution_limit_price if execution_limit_price is not None else price
        self.placed.append({"code": code, "side": side, "qty": qty, "limit": limit})
        return {"order_id": "new-1", "status": "filled", "raw_status": 3,
                "filled_qty": qty, "filled_price": limit, "message": "offline"}


class Runtime:
    def __init__(self, book_dir, gateway):
        self.book_dir = str(book_dir)
        self.gw = gateway
        self.audits = []
        self.risks = []
        self.logs = []
        self.kill = False
        self.live = True

    def param(self, key, default=None):
        values = {"osc_enabled": True, "osc_sell_enabled": False,
                  "osc_backfill_enabled": True, "osc_single_budget": 100000.0,
                  "osc_daily_budget": 400000.0, "osc_order_poll_rounds": 1,
                  "osc_order_poll_sleep_sec": 0.0, "osc_cash_release_poll_rounds": 1,
                  "osc_cash_release_poll_sleep_sec": 0.0,
                  "osc_preplace_probe_enabled": False}
        return values.get(key, default)

    def kill_switch(self):
        return self.kill

    def is_live(self, _context):
        return self.live

    def gateway(self, _context):
        return self.gw

    def audit(self, rec):
        self.audits.append(rec)

    def risk(self, *args, **kwargs):
        self.risks.append(args)

    def log(self, message):
        self.logs.append(str(message))

    def code_to_gm(self, code):
        return "SHSE." + code


class TestCashReleaseRelay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="stage29_relay_")
        self.book = Path(self.tmp.name)
        self.gw = Gateway(960.294434)
        self.rt = Runtime(self.book, self.gw)
        self.context = self.make_context()
        rec = {"code": "600001", "symbol": "SHSE.600001", "side": "BUY",
               "order_id": "order-1", "status": "submitted", "raw_status": 1,
               "qty_placed": 400, "qty_target": 400, "filled_qty": 0,
               "filled_price": None, "filled_notional": 0.0, "price": 9.0,
               "execution_limit_price": 9.9, "execution_ceiling_price": 9.9,
               "budget_price_kind": "reference_limit", "gap": 0.04,
               "qty_remaining": 400}
        self.fills = {"date": DATE, "mode": "live", "buys": [rec], "picks": [],
                      "spares": [], "summary": executor._buys_summary([rec])}
        self.spares = [{"code": "600002", "gap": 0.03, "board": "半导体", "price": 10.0}]
        self.quotes = {"600002": {"price": 10.0, "vwap": 9.5, "ask_v": 500}}
        write_json(self.book / ("fills_%s.json" % DATE), self.fills)
        hooks.reset_day(DATE)
        hooks._STATE.update({
            "date": DATE, "buy_done": True, "fills": self.fills,
            "pending": backfill.pending_from_fills(self.fills), "spares": self.spares,
            "candidates": {"600001": {"prev_close": 9.0},
                           "600002": {"prev_close": 9.0}},
            "done_codes": {"600001"},
            "board_gate": {"version": 2, "date": DATE, "stage": "initial", "round": None,
                           "filter_complete": False,
                           "input_proof": hooks._regime_input_proof(self.context, NOW),
                           "blocked_codes": []},
            "board_gate_unproved": False, "board_gate_persist_failed": False,
        })
        self.assertTrue(hooks.save_day_state(self.rt, DATE))

    def tearDown(self):
        hooks.reset_day(DATE)
        self.tmp.cleanup()

    @staticmethod
    def make_context(regime="range"):
        ctx = valid_regime_ctx(DATE, "SHSE.000001", regime)
        return types.SimpleNamespace(
            last_index_regime=regime, last_index_regime_ctx=ctx,
            board_regime={"SHSE.000001": regime},
            board_regime_ctx={"SHSE.000001": ctx})

    def first_round(self):
        with mock.patch.object(hooks, "fetch_current_snapshot", return_value=self.quotes):
            self.assertEqual(hooks.try_backfill(self.rt, self.context, NOW, DATE, 0), 0)
        relay = hooks._STATE["cash_release_relay"]
        self.assertEqual(relay["status"], "waiting", self.rt.logs + self.rt.audits)
        self.assertAlmostEqual(relay["baseline"], 960.294434)
        self.assertAlmostEqual(relay["expected"], 3960.0)
        self.assertAlmostEqual(relay["required"], 4920.294434)
        self.assertEqual(hooks._STATE["pending"], [])
        self.assertEqual(self.gw.placed, [])
        self.assertEqual(self.gw.cancelled, [("order-1", "600001")])
        self.assertTrue(any(args[1] == "osc_cash_release_unconfirmed"
                            for args in self.rt.risks if len(args) > 1))
        return relay

    def second_round(self, now=dt.datetime(2026, 12, 10, 10, 11)):
        self.gw.cash = 4925.294434
        with mock.patch.object(hooks, "fetch_current_snapshot", return_value=self.quotes):
            return hooks.try_backfill(self.rt, self.context, now, DATE, 1)

    def test_delayed_release_rechecks_original_spare_once_without_second_cancel(self):
        relay = self.first_round()
        hooks.reset_day(DATE)  # 模拟重启，磁盘 waiting 是唯一恢复授权
        self.assertEqual(self.second_round(), 1)
        self.assertEqual(len(self.gw.cancelled), 1)
        self.assertEqual(len(self.gw.placed), 1)
        self.assertEqual(hooks._STATE["cash_release_relay"]["status"], "done")
        self.assertTrue(any(args[1] == "osc_cash_release_recovered"
                            for args in self.rt.risks if len(args) > 1))
        saved = read_json(self.book / ("day_state_%s.json" % DATE))
        self.assertEqual(saved["cash_release_relay"]["incident"], relay["incident"])
        self.assertEqual(saved["cash_release_relay"]["attempt_count"], 1)

        hooks.reset_day(DATE)
        self.assertEqual(self.second_round(), 0)
        self.assertEqual(len(self.gw.cancelled), 1)
        self.assertEqual(len(self.gw.placed), 1)

    def test_executing_after_crash_is_not_a_resend_authorization(self):
        self.first_round()
        hooks._STATE["cash_release_relay"]["status"] = "executing"
        self.assertTrue(hooks.save_day_state(self.rt, DATE))
        hooks.reset_day(DATE)
        self.assertEqual(self.second_round(), 0)
        self.assertEqual(self.gw.placed, [])
        self.assertTrue(any(a.get("reason") == "cash_release_relay_execution_unknown"
                            for a in self.rt.audits))

    def test_relay_guards_stay_fail_closed(self):
        for scenario in ("kill_switch", "deadline", "no_quotes", "proof_mismatch",
                         "done_code"):
            with self.subTest(scenario=scenario):
                self.tearDown()
                self.setUp()
                self.first_round()
                hooks.reset_day(DATE)
                quotes = self.quotes
                now = dt.datetime(2026, 12, 10, 10, 11)
                context = self.context
                if scenario == "kill_switch":
                    self.rt.kill = True
                elif scenario == "deadline":
                    now = dt.datetime(2026, 12, 10, 10, 20)
                elif scenario == "no_quotes":
                    quotes = {}
                elif scenario == "proof_mismatch":
                    context = self.make_context("uni_up")
                elif scenario == "done_code":
                    state = read_json(self.book / ("day_state_%s.json" % DATE))
                    state["done_codes"].append("600002")
                    write_json(self.book / ("day_state_%s.json" % DATE), state)
                self.gw.cash = 4925.294434
                with mock.patch.object(hooks, "fetch_current_snapshot", return_value=quotes):
                    self.assertEqual(hooks.try_backfill(self.rt, context, now, DATE, 1), 0)
                self.assertEqual(self.gw.placed, [])
                self.assertEqual(len(self.gw.cancelled), 1)

    def test_race_ambiguous_identity_and_original_budget_cap_block_or_bound_buy(self):
        relay = self.first_round()
        settled = read_json(self.book / ("fills_%s.json" % DATE))
        base = dict(relay, status="waiting", attempt_count=0)
        kwargs = dict(date=DATE, relay=base, spares=self.spares,
                      prev_close={"600002": 9.0}, quotes=self.quotes, positions={},
                      params={"daily_budget": 400000.0, "single_budget": 100000.0,
                              "cash_headroom": 0.95, "order_poll_rounds": 1,
                              "order_poll_sleep_sec": 0.0,
                              "cash_release_poll_rounds": 1,
                              "cash_release_poll_sleep_sec": 0.0},
                      sleep_fn=lambda _s: None, log=lambda *_a: None)
        self.gw.cash = 4925.294434

        raced = copy.deepcopy(settled)
        raced["buys"][0].update(status="filled", filled_qty=400, filled_price=9.9)
        result = backfill.resume_cash_release_exec(self.gw, fills=raced, **kwargs)
        self.assertEqual(result["note"], "relay_terminal_or_budget_unproved")
        self.assertEqual(self.gw.placed, [])

        duplicate = copy.deepcopy(settled)
        duplicate["buys"].append(copy.deepcopy(duplicate["buys"][0]))
        result = backfill.resume_cash_release_exec(self.gw, fills=duplicate, **kwargs)
        self.assertEqual(result["note"], "relay_terminal_or_budget_unproved")
        self.assertEqual(self.gw.placed, [])

        capped = copy.deepcopy(base)
        capped.update(daily_budget=1200.0, single_budget=1200.0)
        result = backfill.resume_cash_release_exec(
            self.gw, fills=settled, **dict(kwargs, relay=capped))
        self.assertTrue(result["cash_release"]["confirmed"])
        self.assertEqual([row["qty"] for row in self.gw.placed], [100])
        self.assertLessEqual(result["cash_budget"], 1200.0)


class TestWatcherOfflineNotifications(unittest.TestCase):
    def setUp(self):
        watcher._seen_signals.clear()
        watcher._last_push.clear()
        self.patches = [
            mock.patch.object(watcher, "_fill_already_sent", return_value=False),
            mock.patch.object(watcher, "_fill_deadletter_pending", return_value=False),
            mock.patch.object(watcher, "_stock_label", side_effect=lambda code: code),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in self.patches:
            patcher.stop()
        watcher._seen_signals.clear()
        watcher._last_push.clear()

    def test_raw5_and_raw12_once_raw6_never(self):
        with mock.patch.object(watcher, "_push", return_value=True) as push:
            for raw, terminal in ((5, "cancelled"), (12, "expired")):
                rec = {"event": "order_terminal", "time": "2026-12-10 10:08:00",
                       "code": "600001", "side": "BUY", "qty": 400,
                       "order_id": "order-%s" % raw, "raw_status": raw, "terminal": terminal}
                watcher.handle_event(rec)
                watcher.handle_event(dict(rec))
            watcher.handle_event({"event": "order_terminal", "time": "2026-12-10 10:08:00",
                                  "code": "600001", "side": "BUY", "qty": 400,
                                  "order_id": "pending", "raw_status": 6,
                                  "terminal": "pending_cancel"})
        self.assertEqual(push.call_count, 2)
        self.assertNotEqual(push.call_args_list[0].kwargs["message_id"],
                            push.call_args_list[1].kwargs["message_id"])

    def test_failure_and_recovery_share_incident_but_not_dedup_key(self):
        detail = {"incident": "osc_cash_release:2026-12-10:r1:order-1",
                  "source_round": 0, "status": "waiting", "available": 4925.294434,
                  "required": 4920.294434, "expected": 3960.0, "buys_placed": 0}
        with mock.patch.object(watcher, "_push", return_value=True) as push:
            for kind in ("osc_cash_release_unconfirmed", "osc_cash_release_recovered"):
                rec = {"event": "risk", "kind": kind, "code": "",
                       "time": "2026-12-10 10:11:00", "detail": json.dumps(detail)}
                watcher.handle_event(rec)
                watcher.handle_event(dict(rec))
        self.assertEqual(push.call_count, 2)
        self.assertNotEqual(push.call_args_list[0].kwargs["message_id"],
                            push.call_args_list[1].kwargs["message_id"])
        self.assertIn("4920.294434", push.call_args_list[1].args[1])
        self.assertIn("现金恢复不等于候选必然买入", push.call_args_list[1].args[1])


class TestRegimeSidecar(unittest.TestCase):
    def test_premarket_then_eod_idempotent_and_conflict_rejected(self):
        with tempfile.TemporaryDirectory(prefix="stage29_regime_") as td:
            premarket_ctx = valid_regime_ctx(DATE, "SHSE.000001", "uni_down")
            proof = {"market": {key: ("" if value is None else str(value))
                                for key, value in premarket_ctx.items() if key != "degraded"},
                     "boards": {}}
            proof["market"]["degraded"] = []
            first = regime_sidecar.record_premarket(
                td, DATE, proof, gate_enabled=True, now=NOW)
            self.assertEqual(first["status"], "appended")
            self.assertEqual(first["record"]["gate_result"], "blocked")
            self.assertEqual(first["record"]["as_of"], "2026-12-09")
            again = regime_sidecar.record_premarket(
                td, DATE, proof, gate_enabled=True, now=NOW + dt.timedelta(minutes=1))
            self.assertEqual(again["status"], "duplicate_ok")

            detector = lambda **kwargs: ("uni_up", 1.0, valid_regime_ctx(
                DATE, "SHSE.000001", "uni_up", mode="eod"))
            eod_now = dt.datetime(2026, 12, 10, 15, 40)
            eod = osc_decision_regime.run_eod(
                DATE, td, gate_enabled=True, detect_fn=detector, now=eod_now)
            self.assertEqual(eod["status"], "appended")
            self.assertEqual(eod["record"]["gate_result"], "allowed")
            self.assertEqual(osc_decision_regime.run_eod(
                DATE, td, gate_enabled=True, detect_fn=detector,
                now=eod_now + dt.timedelta(minutes=1))["status"], "duplicate_ok")
            lines = Path(eod["path"]).read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual([json.loads(line)["phase"] for line in lines],
                             ["premarket", "eod"])

            changed = copy.deepcopy(proof)
            changed["market"]["regime"] = "uni_up"
            conflict = regime_sidecar.record_premarket(
                td, DATE, changed, gate_enabled=True, now=NOW)
            self.assertEqual(conflict["status"], "duplicate_conflict")
            self.assertEqual(len(Path(eod["path"]).read_text(
                encoding="utf-8").splitlines()), 2)

    def test_eod_inherits_real_premarket_gate_when_not_explicitly_overridden(self):
        with tempfile.TemporaryDirectory(prefix="stage29_regime_gate_") as td:
            ctx = valid_regime_ctx(DATE, "SHSE.000001", "uni_down")
            proof = {"market": dict(ctx, degraded=[])}
            self.assertEqual(regime_sidecar.record_premarket(
                td, DATE, proof, gate_enabled=True, now=NOW)["status"], "appended")
            detector = lambda **kwargs: ("uni_down", 0.0, valid_regime_ctx(
                DATE, "SHSE.000001", "uni_down", mode="eod"))
            inherited = osc_decision_regime.run_eod(
                DATE, td, detect_fn=detector,
                now=dt.datetime(2026, 12, 10, 15, 40))
            self.assertEqual(inherited["status"], "appended")
            self.assertIs(inherited["record"]["gate_enabled"], True)
            self.assertEqual(inherited["record"]["gate_result"], "blocked")

    def test_na_missing_premarket_and_old_date_never_fabricate_history(self):
        with tempfile.TemporaryDirectory(prefix="stage29_regime_") as td:
            record = regime_sidecar.make_record(DATE, "premarket", {}, now=NOW)
            for key in ("regime", "as_of", "gate_result", "input_version"):
                self.assertEqual(record[key], "NA")
            self.assertEqual(record["degraded"], ["NA"])

            detector = lambda **kwargs: ("range", 0.0, valid_regime_ctx(
                DATE, "SHSE.000001", "range", mode="eod"))
            missing = osc_decision_regime.run_eod(
                DATE, td, detect_fn=detector, now=dt.datetime(2026, 12, 10, 15, 40))
            self.assertEqual(missing["status"], "premarket_missing")
            self.assertFalse(Path(missing["path"]).exists())

            old_proof = {"market": valid_regime_ctx("2026-12-09", "SHSE.000001", "range")}
            old_pre = regime_sidecar.record_premarket(
                td, "2026-12-09", old_proof, now=NOW)
            self.assertEqual(old_pre["status"], "rejected_old_date")
            old = osc_decision_regime.run_eod(
                "2026-12-09", td, detect_fn=lambda **kwargs: ("range", 0.0, valid_regime_ctx(
                    "2026-12-09", "SHSE.000001", "range", mode="eod")),
                now=dt.datetime(2026, 12, 10, 15, 40))
            self.assertEqual(old["status"], "rejected_old_date")
            self.assertFalse(Path(old["path"]).exists(),
                             "旧 premarket/EOD 均不得补造历史 sidecar")

    def test_buy_seam_records_sidecar_and_write_failure_does_not_block(self):
        for failure in (False, True):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory(
                    prefix="stage29_regime_hook_") as td:
                gw = Gateway(10000.0)
                rt = Runtime(td, gw)
                context = TestCashReleaseRelay.make_context("range")
                now = dt.datetime(2026, 12, 10, 10, 0)  # 迟到启动：仍在买前留痕
                hooks.reset_day(DATE)
                hooks._STATE.update(prepare=True, morning=True, buy=False)
                calls = []
                sidecar_patch = (mock.patch(
                    "oversold_gap_confirm.regime_sidecar.record_premarket",
                    side_effect=OSError("offline_write_failure")) if failure
                    else mock.patch(
                        "oversold_gap_confirm.regime_sidecar.record_premarket",
                        wraps=regime_sidecar.record_premarket))
                with mock.patch.object(hooks, "try_buy",
                                       side_effect=lambda *_a: calls.append("buy")), \
                        mock.patch.object(hooks, "try_cash_relay", return_value=0), \
                        sidecar_patch:
                    hooks.on_bar(rt, context, now, DATE, now.time())
                self.assertEqual(calls, ["buy"])
                path = regime_sidecar.sidecar_path(td, DATE)
                self.assertEqual(os.path.exists(path), not failure)


if __name__ == "__main__":
    unittest.main(verbosity=2)
