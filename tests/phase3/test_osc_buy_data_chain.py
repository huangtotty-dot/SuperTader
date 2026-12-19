# -*- coding: utf-8 -*-
"""OSC 买侧 10:00 数据链：有界重试、严格校验、零委托闭环与 watcher 专用卡。

全部使用内存 GM/Runtime/Gateway 桩和临时目录；watcher 发送层一律 patch，
不访问真实网络、飞书、柜台或生产账本。

运行：python -m unittest tests.phase3.test_osc_buy_data_chain -v
"""
import datetime as dt
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

_ROOT = Path(__file__).resolve().parents[2]
_AUTO = _ROOT / "execution" / "auto"
_GM_BRIDGE = _ROOT / "execution" / "auto" / "_gm" / "gm_bridge"
for _p in (str(_ROOT), str(_AUTO), str(_GM_BRIDGE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from oversold_gap_confirm import executor as ex  # noqa: E402
from oversold_gap_confirm import hooks  # noqa: E402


NOW = dt.datetime(2026, 12, 2, 10, 0, 0)
DAY = NOW.date().isoformat()
CODES = ("600001", "600002", "000001")


def _symbol(code):
    return ("SHSE." if str(code)[:1] in "569" else "SZSE.") + str(code)


def _row(symbol, **changes):
    row = {"symbol": symbol, "eob": NOW, "open": 11.0, "high": 11.8,
           "low": 10.1, "close": 11.5, "volume": 1000.0, "amount": 11400.0}
    row.update(changes)
    return row


def _df(symbols):
    return pd.DataFrame([_row(s) for s in symbols])


class _Gateway:
    def __init__(self):
        self.placed = []

    def get_cash(self):
        return 1_000_000.0

    def get_positions(self):
        return {}

    def place_order(self, code, side, qty, price, execution_limit_price=None):
        limit = execution_limit_price if execution_limit_price is not None else price
        self.placed.append((code, side, qty, limit))
        return {"order_id": "test_%d" % len(self.placed), "status": "submitted",
                "filled_qty": 0, "filled_price": None, "message": ""}

    def poll_order(self, order_id, code):
        return {"order_id": order_id, "status": "submitted", "raw_status": 1,
                "filled_qty": 0, "filled_price": None, "message": ""}


class _GM:
    ADJUST_PREV = 1

    def __init__(self, handler):
        self._handler = handler

    def history(self, **kwargs):
        return self._handler(**kwargs)


class _RT:
    def __init__(self, book_dir, history_handler, params=None):
        self.book_dir = str(book_dir)
        self.gm = _GM(history_handler)
        self.gw = _Gateway()
        self.calls = []
        self.audits = []
        self.risks = []
        self.logs = []
        self.params = {
            "osc_enabled": True, "osc_sell_enabled": False,
            "osc_backfill_enabled": False, "osc_pack_v2": "0",
            "osc_top_n": 4, "osc_single_budget": 100000.0,
            "osc_daily_budget": 400000.0, "osc_cash_headroom": 0.95,
            "osc_order_poll_rounds": 0, "osc_order_poll_sleep_sec": 0.0,
            "osc_buy_data_retry_sleep_sec": 0.0,
        }
        self.params.update(params or {})

    def sdk_call(self, desc, fn, *args, **kwargs):
        self.calls.append({"desc": desc, "kwargs": dict(getattr(fn, "keywords", {}) or {})})
        return fn(*args, **kwargs)

    def code_to_gm(self, code):
        return _symbol(code)

    def param(self, key, default=None):
        return self.params.get(key, default)

    def gateway(self, context):
        return self.gw

    def kill_switch(self):
        return False

    def is_live(self, context):
        return True

    def audit(self, rec):
        self.audits.append(rec)

    def risk(self, now, kind, detail, code=""):
        self.risks.append({"time": str(now), "kind": kind, "detail": detail, "code": code})

    def log(self, *args, **kwargs):
        self.logs.append(" ".join(str(a) for a in args))


def _read_json(book_dir, name):
    return json.loads(Path(book_dir, name).read_text(encoding="utf-8"))


def _assert_zero_artifacts(testcase, book_dir, reason):
    fills = _read_json(book_dir, "fills_%s.json" % DAY)
    report = _read_json(book_dir, "exec_report_%s.json" % DAY)
    state = _read_json(book_dir, "day_state_%s.json" % DAY)
    testcase.assertEqual(fills["note"], reason)
    testcase.assertEqual(fills["summary"]["skip_reason"], reason)
    testcase.assertEqual(report["summary"], fills["summary"])
    testcase.assertEqual(fills["buys"], [])
    testcase.assertEqual(fills["picks"], [])
    testcase.assertEqual(fills["spares"], [])
    testcase.assertEqual(state["pending"], [])
    testcase.assertEqual(state["spares"], [])
    testcase.assertTrue(state["buy_done"])
    testcase.assertTrue(hooks._STATE["buy_done"])
    return fills, report, state


class TestOscBuyDataChain(unittest.TestCase):
    def setUp(self):
        hooks.reset_day(DAY)
        self.addCleanup(hooks.reset_day, DAY)
        self._gate = mock.patch.object(
            hooks, "_board_buy_candidates",
            side_effect=lambda context, codes, now: {
                "allowed": list(codes), "blocked": [], "unavailable": []})
        self._gate.start()
        self.addCleanup(self._gate.stop)
        # 本专项 book_dir 直接用临时根；快照也留在该临时树，绝不写测试目录之外。
        self._sample_path = mock.patch.object(
            hooks, "gate_sample_path",
            side_effect=lambda book_dir, date: (str(Path(book_dir, "gate_samples", date + ".json"))
                                                if book_dir else None))
        self._sample_path.start()
        self.addCleanup(self._sample_path.stop)

    def _candidates(self, codes=CODES, ma20=12.0):
        hooks._STATE["candidates"] = {
            c: {"prev_close": 10.0, "ma20": ma20, "board": "测试", "name": c}
            for c in codes}

    def test_initial_exception_retry_success_fixed_window_and_single_executor(self):
        responses = iter([RuntimeError("GM timeout"), _df([_symbol(c) for c in CODES])])

        def history(**kwargs):
            value = next(responses)
            if isinstance(value, Exception):
                raise value
            return value

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates()
            executor_calls = []

            def fake_exec(gateway, date, **kwargs):
                executor_calls.append(kwargs)
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks")

            with mock.patch.object(hooks.executor, "run_buy_exec", side_effect=fake_exec):
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            self.assertEqual(len(executor_calls), 1)
            self.assertEqual(set(executor_calls[0]["bars"]), set(CODES))
            self.assertEqual(len(rt.calls), 2)
            for call in rt.calls:
                kw = call["kwargs"]
                self.assertEqual(call["desc"], "osc_10am_bars")
                self.assertEqual(kw["frequency"], "1800s")
                self.assertEqual(kw["start_time"], DAY + " 09:25:00")
                self.assertEqual(kw["end_time"], DAY + " 10:01:00")
                self.assertEqual(kw["fields"], "symbol,eob,open,high,low,close,volume,amount")
                self.assertEqual(kw["adjust"], rt.gm.ADJUST_PREV)
                self.assertTrue(kw["df"])
            self.assertEqual(set(rt.calls[0]["kwargs"]["symbol"]), {_symbol(c) for c in CODES})
            self.assertEqual(set(rt.calls[1]["kwargs"]["symbol"]), {_symbol(c) for c in CODES})
            status = next(a["data_status"] for a in rt.audits if a.get("event") == "osc_buy_data")
            self.assertEqual(status["attempts"], 2)
            self.assertEqual(status["retry_rounds"], 1)
            self.assertEqual(status["window"]["decision_now"], NOW.isoformat())
            self.assertEqual(status["source"], "gm.history")
            self.assertEqual(status["backup"], "not_qualified")
            self.assertTrue(status["had_failure"])
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_recovered"])
            self.assertEqual(rt.gw.placed, [])

    def test_final_exception_zero_orders_complete_artifacts(self):
        def history(**kwargs):
            raise TimeoutError("offline timeout")

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates()
            with mock.patch.object(hooks.executor, "run_buy_exec") as run, \
                    mock.patch.object(hooks.executor, "_latest_sent_ma", return_value=37.5):
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            self.assertEqual(len(rt.calls), 3, "首轮 + 最多两轮，同次 try_buy 内结束")
            fills, _, _ = _assert_zero_artifacts(self, td, "fetch_failed")
            status = fills["summary"]["data_status"]
            for key in ("requested", "valid", "missing", "invalid", "duplicates",
                        "errors", "attempts", "source", "window"):
                self.assertIn(key, status)
            self.assertEqual(status["attempts"], 3)
            self.assertEqual(status["retry_rounds"], 2)
            self.assertEqual(status["valid"], [])
            self.assertEqual(set(status["missing"]), set(CODES))
            self.assertEqual(len(status["errors"]), 3)
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_failure"])
            detail = json.loads(rt.risks[0]["detail"])
            self.assertEqual(detail["candidates"], 3)
            self.assertEqual(detail["valid"], 0)
            self.assertEqual(detail["disposition"], "zero_orders:fetch_failed")
            self.assertIs(detail["day_state_persisted"], True)
            self.assertEqual(rt.gw.placed, [])
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(encoding="utf-8"))
            self.assertEqual(sample["schema"], 2)
            self.assertEqual(set(sample["candidates"]), set(CODES))
            self.assertEqual(sample["bars"], {})
            self.assertFalse(sample["coverage"]["complete"])
            self.assertEqual(sample["execution_params"]["top_n"], 4)
            self.assertIn("gap_cap", sample["execution_params"])
            self.assertEqual(sample["execution_params"]["temp"], 37.5)

            # 不得依赖下一根 on_bar 自动重试；当日 buy_done 直接挡住。
            # 同时关闭预筛兜底，确保本专项只进入被测买侧，不触其他生产数据源。
            hooks._STATE["prepare"] = True
            hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=1), DAY,
                         (NOW + dt.timedelta(minutes=1)).time())
            self.assertEqual(len(rt.calls), 3)

    def test_day_state_persist_failure_alerts_and_stays_zero_orders(self):
        def history(**kwargs):
            raise TimeoutError("offline timeout")

        for label, outcome in (("returned_false", False),
                               ("raised_exception", OSError("disk offline"))):
            with self.subTest(outcome=label), tempfile.TemporaryDirectory() as td:
                hooks.reset_day(DAY)
                rt = _RT(td, history, {"osc_buy_data_retry_rounds": 0})
                self._candidates()
                save_effect = ({"side_effect": outcome} if isinstance(outcome, Exception)
                               else {"return_value": outcome})
                stamp_results = []
                real_stamp = hooks._stamp_after_buy

                def recording_stamp(*args, **kwargs):
                    result = real_stamp(*args, **kwargs)
                    stamp_results.append(result)
                    return result

                with mock.patch.object(hooks, "save_day_state", **save_effect) as save, \
                        mock.patch.object(hooks, "_stamp_after_buy",
                                          side_effect=recording_stamp) as stamp, \
                        mock.patch.object(hooks.executor, "run_buy_exec") as run:
                    self.assertEqual(hooks.try_buy(rt, None, NOW), 0)

                save.assert_called_once()
                stamp.assert_called_once()
                self.assertEqual(stamp_results, [False])
                run.assert_not_called()
                self.assertEqual(rt.gw.placed, [])
                self.assertTrue(hooks._STATE["buy_done"], "仅内存置位不等于已经落盘")
                self.assertFalse(Path(td, "day_state_%s.json" % DAY).exists())

                fills = _read_json(td, "fills_%s.json" % DAY)
                report = _read_json(td, "exec_report_%s.json" % DAY)
                self.assertEqual(fills["note"], "fetch_failed")
                self.assertEqual(fills["buys"], [])
                self.assertEqual(fills["picks"], [])
                self.assertEqual(fills["spares"], [])
                self.assertEqual(report["summary"], fills["summary"])
                self.assertNotIn("day_state_persisted", fills["summary"]["data_status"],
                                 "fills 写盘后不得靠修改内存数据伪造持久化证明")

                self.assertEqual([r["kind"] for r in rt.risks],
                                 ["osc_day_state_persist_failed", "osc_buy_data_failure"])
                self.assertIn("重启防重无保证", rt.risks[0]["detail"])
                self.assertTrue(any("补单状态登记失败" in line and "重启防重无保证" in line
                                    for line in rt.logs))
                failure = json.loads(rt.risks[1]["detail"])
                self.assertIs(failure["day_state_persisted"], False)
                self.assertEqual(failure["disposition"], "zero_orders:fetch_failed")

    def test_restart_buy_done_prevents_new_fetch_and_orders(self):
        def history(**kwargs):
            raise RuntimeError("still down")

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates()
            self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            calls_before = len(rt.calls)
            # 模拟进程重启：内存标记清空，仅从临时目录中的 day_state 回读。
            hooks.reset_day(DAY)
            self._candidates()
            hooks._STATE["prepare"] = True
            hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=2), DAY,
                         (NOW + dt.timedelta(minutes=2)).time())
            self.assertEqual(len(rt.calls), calls_before)
            self.assertEqual(rt.gw.placed, [])
            self.assertTrue(hooks._STATE["buy_done"])

    def test_empty_bars_no_bars_not_no_picks(self):
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, lambda **kwargs: pd.DataFrame())
            self._candidates()
            with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "no_bars")
            status = fills["summary"]["data_status"]
            self.assertEqual(status["attempts"], 3)
            self.assertEqual(status["errors"], [])
            self.assertEqual(set(status["missing"]), set(CODES))

    def test_strict_parser_rejects_stale_missing_scale_duplicates_and_bad_ohlc(self):
        codes = ["600001", "600002", "600003", "600004", "600005", "600006", "600007"]
        missing_high = _row(_symbol(codes[1]))
        missing_high.pop("high")
        rows = [
            _row(_symbol(codes[0]), eob=NOW - dt.timedelta(days=1)),
            missing_high,
            _row(_symbol(codes[2]), amount=99000.0),  # VWAP=99，超出高低价
            _row(_symbol(codes[3])),
            _row(_symbol(codes[3]), close=11.6, amount=11400.0),
            _row(_symbol(codes[4]), high=9.0),         # high < low/open/close
            _row(_symbol(codes[5]), volume=0.0, amount=0.0),
            _row(_symbol(codes[6]), eob=NOW.replace(hour=9, minute=59)),
        ]
        out, invalid, duplicates, row_errors = hooks._parse_10am_response(
            rows, codes, NOW, symbol_to_code={_symbol(c): c for c in codes})
        self.assertEqual(out, {})
        self.assertIn("stale_date", invalid[codes[0]])
        self.assertIn("missing_field:high", invalid[codes[1]])
        self.assertIn("vwap_out_of_range", invalid[codes[2]])
        self.assertIn("duplicate_rows", invalid[codes[3]])
        self.assertEqual(duplicates, [codes[3]])
        self.assertIn("high_low_invalid", invalid[codes[4]])
        self.assertIn("volume_not_positive", invalid[codes[5]])
        self.assertIn("eob_not_1000", invalid[codes[6]])
        self.assertEqual(row_errors, [])

        # 非请求集 symbol 不得映射成本地代码；NaN/inf 也不能进入有效棒。
        extra, nan_code = "600009", "600010"
        out, invalid, _, rejected = hooks._parse_10am_response(
            [_row(_symbol(extra)), _row(_symbol(nan_code), close=float("nan"))],
            [nan_code], NOW, symbol_to_code={_symbol(nan_code): nan_code})
        self.assertEqual(out, {})
        self.assertIn("non_finite:close", invalid[nan_code])
        self.assertEqual(rejected[0]["reason"], "symbol_not_requested")

    def test_invalid_data_zero_orders_data_invalid(self):
        bad = _row(_symbol(CODES[0]), eob=NOW - dt.timedelta(days=1))
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, lambda **kwargs: pd.DataFrame([bad]),
                     {"osc_buy_data_retry_rounds": 0})
            self._candidates(CODES[:1])
            with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "data_invalid")
            status = fills["summary"]["data_status"]
            self.assertIn("stale_date", status["invalid"][CODES[0]])
            self.assertEqual(rt.gw.placed, [])

    def test_partial_valid_still_missing_is_data_incomplete_and_zero_orders(self):
        def history(**kwargs):
            if len(kwargs["symbol"]) == len(CODES):
                return _df([_symbol(CODES[0])])
            return pd.DataFrame()

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates()
            with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "data_incomplete")
            status = fills["summary"]["data_status"]
            self.assertEqual(status["valid"], [CODES[0]])
            self.assertEqual(set(status["missing"]), set(CODES[1:]))
            # 重试请求只含未解决代码，已有效代码不得重复请求。
            for call in rt.calls[1:]:
                self.assertNotIn(_symbol(CODES[0]), call["kwargs"]["symbol"])
            self.assertEqual(rt.gw.placed, [])
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(encoding="utf-8"))
            self.assertEqual(set(sample["candidates"]), set(CODES))
            self.assertEqual(set(sample["bars"]), {CODES[0]})
            self.assertEqual(set(sample["coverage"]["missing_bars"]), set(CODES[1:]))
            self.assertFalse(sample["coverage"]["complete"])

    def test_gate_sample_failure_never_changes_zero_order_data_failure(self):
        for outcome in (False, OSError("snapshot disk offline")):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as td:
                hooks.reset_day(DAY)
                rt = _RT(td, lambda **kwargs: pd.DataFrame(),
                         {"osc_buy_data_retry_rounds": 0})
                self._candidates()
                patch = ({"return_value": outcome} if outcome is False
                         else {"side_effect": outcome})
                with mock.patch.object(hooks, "_persist_gate_sample", **patch) as persist, \
                        mock.patch.object(hooks.executor, "run_buy_exec") as run:
                    self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
                persist.assert_called_once()
                run.assert_not_called()
                _assert_zero_artifacts(self, td, "no_bars")
                self.assertEqual(rt.gw.placed, [])
                self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_failure"])

    def test_retry_executor_and_orders_at_most_once_across_on_bar_and_restart(self):
        responses = iter([RuntimeError("first failed"), None])

        def history(**kwargs):
            value = next(responses)
            if value is not None:
                return value
            if len([c for c in rt.calls]) >= 2:
                return _df(kwargs["symbol"])
            raise AssertionError("unreachable")

        # 第一个元素异常；第二次由 history 按真实请求代码生成有效棒。
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates()
            hooks._STATE["prepare"] = True
            original = hooks.executor.run_buy_exec
            with mock.patch.object(hooks.executor, "run_buy_exec", wraps=original) as run:
                hooks.on_bar(rt, None, NOW, DAY, NOW.time())
                self.assertEqual(run.call_count, 1)
                self.assertEqual(len(rt.gw.placed), 3)
                self.assertEqual(len(rt.calls), 2)
                # 同进程后续 bar 不重入；重启回读 buy_done 也不重入。
                hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=1), DAY,
                             (NOW + dt.timedelta(minutes=1)).time())
                hooks.reset_day(DAY)
                self._candidates()
                hooks._STATE["prepare"] = True
                hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=2), DAY,
                             (NOW + dt.timedelta(minutes=2)).time())
                self.assertEqual(run.call_count, 1)
            self.assertEqual(len(rt.gw.placed), 3, "重试/后续 bar/重启均不得重复下单")
            self.assertEqual(len(rt.calls), 2)
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_recovered"])

    def test_complete_data_normal_no_picks_is_not_failure(self):
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, lambda **kwargs: _df(kwargs["symbol"]))
            self._candidates(ma20=8.0)  # 非超跌：完整数据正常筛选后无 picks
            self._candidates()
            hooks._STATE["candidates"] = {
                c: {"prev_close": 10.0, "ma20": 8.0, "board": "测试", "name": c}
                for c in CODES}
            original = hooks.executor.run_buy_exec
            with mock.patch.object(hooks.executor, "run_buy_exec", wraps=original) as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            self.assertEqual(run.call_count, 1)
            fills = _read_json(td, "fills_%s.json" % DAY)
            self.assertEqual(fills["note"], "no_picks")
            self.assertNotIn(fills["summary"].get("skip_reason"),
                             {"fetch_failed", "no_bars", "data_invalid", "data_incomplete"})
            self.assertEqual(fills["picks"], [])
            self.assertEqual(rt.gw.placed, [])
            self.assertEqual(rt.risks, [])
            status = next(a["data_status"] for a in rt.audits if a.get("event") == "osc_buy_data")
            self.assertFalse(status["had_failure"])
            self.assertEqual(status["attempts"], 1)
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(encoding="utf-8"))
            self.assertTrue(sample["coverage"]["complete"])
            self.assertEqual(sample["execution_params"]["top_n"], 4)
            self.assertIsNone(sample["execution_params"]["gap_cap"])  # 本 RT 固定 osc_pack_v2=0
            self.assertEqual(set(sample["board_gate"]["allowed"]), set(CODES))

    def test_retry_chunking_and_injected_monotonic_budget(self):
        codes = [str(600000 + i) for i in range(81)]
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, lambda **kwargs: pd.DataFrame(),
                     {"osc_buy_data_retry_rounds": 1})
            bars, status = hooks.fetch_10am_bars(rt, codes, NOW,
                                                 monotonic=lambda: 0.0, sleep_fn=lambda _: None)
            self.assertEqual(bars, {})
            self.assertEqual([len(c["kwargs"]["symbol"]) for c in rt.calls], [81, 40, 40, 1])
            self.assertEqual(status["attempts"], 4)
            self.assertEqual(status["retry_rounds"], 1)
            self.assertEqual(status["config"]["time_budget_sec"], 45.0)

        class Clock:
            value = 0.0
            sleeps = []

            def __call__(self):
                return self.value

            def sleep(self, sec):
                self.sleeps.append(sec)
                self.value += sec

        clock = Clock()
        codes = [str(600000 + i) for i in range(41)]

        def slow_empty(**kwargs):
            clock.value += 6.0
            return pd.DataFrame()

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, slow_empty,
                     {"osc_buy_data_retry_rounds": 2, "osc_buy_data_retry_sleep_sec": 2.0,
                      "osc_buy_data_time_budget_sec": 10.0})
            _, status = hooks.fetch_10am_bars(rt, codes, NOW,
                                              monotonic=clock, sleep_fn=clock.sleep)
            self.assertEqual([len(c["kwargs"]["symbol"]) for c in rt.calls], [41, 40])
            self.assertEqual(clock.sleeps, [2.0])
            self.assertEqual(status["stop_reason"], "time_budget")
            self.assertEqual(status["attempts"], 2)


class TestOscBuyDataWatcher(unittest.TestCase):
    def setUp(self):
        self.watcher = importlib.import_module("watcher")
        self.watcher._seen_signals.clear()
        self.watcher._last_push.clear()
        self.addCleanup(self.watcher._seen_signals.clear)
        self.addCleanup(self.watcher._last_push.clear)

    def _rec(self, kind, incident="2026-12-02T10:00:00"):
        return {"event": "risk", "time": incident, "code": "", "kind": kind,
                "detail": json.dumps({
                    "incident": incident, "candidates": 81, "valid": 80,
                    "retry_rounds": 2, "attempts": 4, "source": "gm.history",
                    "backup": "not_qualified", "skip_reason": "data_incomplete",
                    "disposition": "zero_orders:data_incomplete"}, ensure_ascii=False)}

    def test_failure_recovery_cards_and_kind_aware_dedup(self):
        failure = self._rec("osc_buy_data_failure")
        recovered = self._rec("osc_buy_data_recovered")
        with mock.patch.object(self.watcher, "_push", return_value=True) as send:
            self.assertTrue(self.watcher.handle_event(failure))
            self.assertFalse(self.watcher.handle_event(failure), "同 incident 故障只推一次")
            self.assertTrue(self.watcher.handle_event(recovered), "kind 不同不得互相去重")
            self.assertFalse(self.watcher.handle_event(recovered))
        self.assertEqual(send.call_count, 2)
        failure_title, failure_body, failure_level = send.call_args_list[0].args
        recovery_title, recovery_body, recovery_level = send.call_args_list[1].args
        self.assertIn("OSC买侧数据故障", failure_title)
        self.assertIn("掘金模拟盘", failure_title)
        self.assertIn("OSC买侧数据恢复", recovery_title)
        self.assertIn("掘金模拟盘", recovery_title)
        self.assertEqual((failure_level, recovery_level), ("red", "green"))
        for body in (failure_body, recovery_body):
            for text in ("候选数：81", "有效数：80", "重试次数：2 轮",
                         "来源：gm.history", "最终处置："):
                self.assertIn(text, body)
        self.assertIn("零委托", failure_body)
        self.assertIn("day_state 保存结果未确认", failure_body)
        self.assertNotIn("已落盘", failure_body)
        self.assertIn("继续既有买侧筛选/执行", recovery_body)

    def test_failure_card_reports_day_state_failure_without_false_promise(self):
        rec = self._rec("osc_buy_data_failure", "2026-12-02T10:00:02")
        payload = json.loads(rec["detail"])
        payload["day_state_persisted"] = False
        rec["detail"] = json.dumps(payload, ensure_ascii=False)
        with mock.patch.object(self.watcher, "_push", return_value=True) as send:
            self.assertTrue(self.watcher.handle_event(rec))
        body = send.call_args.args[1]
        self.assertIn("零委托（data_incomplete）", body)
        self.assertIn("day_state 保存失败", body)
        self.assertIn("重启防重无保证", body)
        self.assertNotIn("已落盘", body)
        self.assertNotIn("day_state 保存成功", body)

    def test_failed_send_is_not_deduped_and_can_retry(self):
        rec = self._rec("osc_buy_data_failure", "2026-12-02T10:00:01")
        with mock.patch.object(self.watcher, "_push", side_effect=[False, True]) as send:
            self.assertFalse(self.watcher.handle_event(rec))
            self.assertTrue(self.watcher.handle_event(rec))
        self.assertEqual(send.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
