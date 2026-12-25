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

import numpy as np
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

    def test_single_missing_after_targeted_retry_isolated_and_remaining_pool_continues(self):
        good, missing = CODES[:2]

        def history(**kwargs):
            if set(kwargs["symbol"]) == {_symbol(good), _symbol(missing)}:
                return _df([_symbol(good)])
            if kwargs["symbol"] == [_symbol(missing)]:
                return pd.DataFrame()
            raise AssertionError("unexpected request")

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history)
            self._candidates((good, missing))
            executor_calls = []

            def fake_exec(gateway, date, **kwargs):
                executor_calls.append(kwargs)
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks")

            with mock.patch.object(hooks.executor, "run_buy_exec", side_effect=fake_exec) as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_called_once()
            self.assertEqual(set(executor_calls[0]["bars"]), {good})
            self.assertEqual(len(rt.calls), 3, "全池首轮 + 缺棒票两次独立重试")
            status = next(a["data_status"] for a in rt.audits if a.get("event") == "osc_buy_data")
            self.assertEqual(status["disposition"], "continue_with_isolation")
            self.assertEqual(status["isolated"], {missing: ["missing_bars_after_targeted_retry"]})
            self.assertEqual(status["eligible_codes"], [good])
            self.assertEqual(status["blocking_global"], [])
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(encoding="utf-8"))
            self.assertFalse(sample["coverage"]["complete"], "隔离留证不得伪称全池数据完整")
            self.assertEqual(sample["coverage"]["missing_bars"], [missing])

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


class TestOscBuyDataEvidence(unittest.TestCase):
    """A. 原始非法行结构化留证（2026-12-21 任务书第四节）。"""

    def test_vwap_out_of_range_preserves_raw_fields_and_derived_vwap(self):
        code, symbol = "688130", "SHSE.688130"
        row = {
            "symbol": symbol, "eob": pd.Timestamp(NOW),
            "open": np.float64(10.0), "high": np.float64(10.5),
            "low": np.float64(9.5), "close": np.float64(10.0),
            "volume": np.int64(1000), "amount": np.float64(100000.0),
        }
        out, invalid, duplicates, row_errors, evidence = hooks._parse_10am_response_detailed(
            [row], [code], NOW, symbol_to_code={symbol: code},
            attempt=3, round_idx=2, chunk_idx=0)
        self.assertEqual(out, {})
        self.assertEqual(invalid, {code: ["vwap_out_of_range"]})
        self.assertEqual(duplicates, [])
        self.assertEqual(row_errors, [])
        entries = evidence["invalid"][code]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["attempt"], 3)
        self.assertEqual(entry["round"], 2)
        self.assertEqual(entry["chunk"], 0)
        self.assertEqual(entry["row_index"], 0)
        self.assertEqual(entry["code"], code)
        self.assertEqual(entry["symbol"], symbol)
        self.assertEqual(entry["reasons"], ["vwap_out_of_range"])
        self.assertEqual(set(entry["raw"]), set(hooks._OSC_10AM_FIELDS))
        self.assertEqual(entry["raw"]["eob"], NOW.strftime("%Y-%m-%d %H:%M:%S"))
        self.assertAlmostEqual(entry["raw"]["volume"], 1000.0)
        self.assertAlmostEqual(entry["raw"]["amount"], 100000.0)
        self.assertAlmostEqual(entry["derived"]["vwap"], 100.0)
        self.assertEqual(evidence["row_counts"], {code: 1})
        json.dumps(evidence, ensure_ascii=False, allow_nan=False)

        # 四元组兼容入口仍可用。
        out4, invalid4, duplicates4, row_errors4 = hooks._parse_10am_response(
            [row], [code], NOW, symbol_to_code={symbol: code})
        self.assertEqual((out4, invalid4, duplicates4, row_errors4),
                         (out, invalid, duplicates, row_errors))

    def test_multiple_invalid_codes_keep_separate_evidence(self):
        codes = ["600001", "600002"]
        rows = [
            _row(_symbol("600001"), amount=99000.0),       # vwap_out_of_range
            _row(_symbol("600002"), close=float("nan")),   # non_finite:close
        ]
        out, invalid, _, _, evidence = hooks._parse_10am_response_detailed(
            pd.DataFrame(rows), codes, NOW,
            symbol_to_code={_symbol(c): c for c in codes},
            attempt=1, round_idx=0, chunk_idx=0)
        self.assertEqual(out, {})
        self.assertIn("vwap_out_of_range", invalid["600001"])
        self.assertIn("non_finite:close", invalid["600002"])
        self.assertEqual(set(evidence["invalid"]), set(codes))
        e1 = evidence["invalid"]["600001"][0]
        e2 = evidence["invalid"]["600002"][0]
        self.assertEqual(e1["code"], "600001")
        self.assertEqual(e2["code"], "600002")
        self.assertEqual(e1["reasons"], invalid["600001"])
        self.assertEqual(e2["reasons"], invalid["600002"])
        self.assertAlmostEqual(e1["raw"]["amount"], 99000.0)
        self.assertIsNone(e2["raw"]["close"])
        self.assertAlmostEqual(e1["derived"]["vwap"], 99.0)
        self.assertAlmostEqual(e2["derived"]["vwap"], 11.4)
        json.dumps(evidence, ensure_ascii=False, allow_nan=False)

    def test_duplicate_rows_preserve_all_target_raw_rows(self):
        code, symbol = "600003", _symbol("600003")
        rows = [
            _row(symbol, close=11.5, amount=11400.0),
            _row(symbol, close=11.6, amount=11600.0),
        ]
        out, invalid, duplicates, _, evidence = hooks._parse_10am_response_detailed(
            rows, [code], NOW, symbol_to_code={symbol: code},
            attempt=1, round_idx=0, chunk_idx=0)
        self.assertEqual(out, {})
        self.assertEqual(duplicates, [code])
        self.assertEqual(invalid[code], ["duplicate_rows"])
        entries = evidence["invalid"][code]
        self.assertEqual(len(entries), 2)
        self.assertEqual([e["row_index"] for e in entries], [0, 1])
        self.assertEqual([e["raw"]["close"] for e in entries], [11.5, 11.6])
        self.assertEqual([e["raw"]["amount"] for e in entries], [11400.0, 11600.0])
        self.assertTrue(all(e["reasons"] == ["duplicate_rows"] for e in entries))
        self.assertEqual(evidence["row_counts"][code], 2)
        json.dumps(evidence, ensure_ascii=False, allow_nan=False)

    def test_nan_inf_and_numpy_scalars_are_strict_json_safe(self):
        code, symbol = "600004", _symbol("600004")
        row = _row(symbol, open=np.float64(11.0), high=np.float64(11.8),
                   low=np.float64(10.1), close=np.nan,
                   volume=np.int64(1000), amount=np.inf)
        out, invalid, _, _, evidence = hooks._parse_10am_response_detailed(
            [row], [code], NOW, symbol_to_code={symbol: code},
            attempt=2, round_idx=1, chunk_idx=0)
        self.assertEqual(out, {})
        self.assertIn("non_finite:close", invalid[code])
        self.assertIn("non_finite:amount", invalid[code])
        entry = evidence["invalid"][code][0]
        self.assertIsNone(entry["raw"]["close"])
        self.assertIsNone(entry["raw"]["amount"])
        self.assertEqual(entry["raw"]["open"], 11.0)
        self.assertEqual(entry["raw"]["volume"], 1000)
        dumped = json.dumps(evidence, ensure_ascii=False, allow_nan=False)
        for token in ("NaN", "Infinity", "-Infinity"):
            self.assertNotIn(token, dumped)

    def test_unattributable_row_errors_keep_fields_row_index_and_reason(self):
        rows = [
            "not-a-mapping",
            {"open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5,
             "volume": 100.0, "amount": 150.0},        # no symbol
            _row(_symbol("999999")),                  # not requested
        ]
        out, invalid, _, row_errors, evidence = hooks._parse_10am_response_detailed(
            rows, ["600001"], NOW, symbol_to_code={_symbol("600001"): "600001"},
            attempt=1, round_idx=0, chunk_idx=0)
        self.assertEqual(out, {})
        self.assertEqual(invalid, {})
        self.assertEqual([r["reason"] for r in row_errors],
                         ["row_not_mapping", "missing_field:symbol",
                          "symbol_not_requested"])
        self.assertTrue(all(r.get("row_index") is not None for r in row_errors))
        self.assertIn("value", row_errors[0]["raw"])
        self.assertEqual(row_errors[1]["raw"]["open"], 1.0)
        self.assertEqual(row_errors[2]["raw"]["symbol"], _symbol("999999"))
        self.assertEqual(len(evidence["row_errors"]), 3)
        for rec, entry in zip(row_errors, evidence["row_errors"]):
            self.assertEqual(entry["row_index"], rec["row_index"])
            self.assertEqual(entry["reasons"], [rec["reason"]])
            self.assertIn("raw", entry)
        json.dumps(evidence, ensure_ascii=False, allow_nan=False)

    def test_fetch_status_retains_round_evidence_and_final_invalid_rows(self):
        bad, good = "688130", "600001"

        def history(**kwargs):
            rows = []
            for sym in kwargs["symbol"]:
                code = str(sym).split(".")[-1]
                if code == bad:
                    rows.append(_row(sym, amount=99000.0))
                else:
                    rows.append(_row(sym))
            return pd.DataFrame(rows)

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history, {"osc_buy_data_retry_rounds": 1})
            _, status = hooks.fetch_10am_bars(rt, [bad, good], NOW)
        self.assertEqual(status["invalid"], {bad: ["vwap_out_of_range"]})
        self.assertEqual(status["invalid_row_counts"], {bad: 1})
        self.assertEqual(status["disposition"], "continue_with_isolation")
        self.assertEqual(status["isolated"], {bad: ["vwap_out_of_range"]})
        self.assertEqual(status["isolated_count"], 1)
        self.assertEqual(len(status["evidence"]), 2, "首轮+重试轮均保留原始留证")
        self.assertEqual({e["attempt"] for e in status["evidence"]}, {1, 2})
        self.assertTrue(status["invalid_evidence"][bad])
        self.assertTrue(status["attempt_details"][0]["invalid_evidence"][bad])
        self.assertTrue(status["attempt_details"][1]["invalid_evidence"][bad])
        json.dumps(status, ensure_ascii=False, allow_nan=False)


class TestOscBuyDataDisposition(unittest.TestCase):
    """B. 集中处置纯函数（任务书 3.1／3.2）。"""

    @staticmethod
    def _status(requested, valid, incomplete=None, invalid=None, missing=None,
                duplicates=None, row_errors=None, errors=None, **extra):
        if incomplete is None:
            incomplete = [c for c in requested if c not in valid]
        status = {
            "requested": list(requested), "requested_count": len(requested),
            "valid": list(valid), "valid_count": len(valid),
            "incomplete": list(incomplete), "missing": list(missing or []),
            "invalid": dict(invalid or {}), "duplicates": list(duplicates or []),
            "row_errors": list(row_errors or []), "errors": list(errors or []),
        }
        status.update(extra)
        return status

    def test_legacy_status_without_requested_preserves_projection_parity(self):
        """旧调用方省略 requested 时，投影与旧裁决必须从同一状态集合推导请求域。"""
        st = self._status(["600001", "600002"], ["600001", "600002"])
        st.pop("requested")
        bars = {code: {"close": 10.0} for code in st["valid"]}
        legacy = hooks.classify_buy_data_disposition(st)
        quality, parity = hooks._buy_data_quality_projection(st, bars, legacy)
        self.assertTrue(parity, quality)
        self.assertEqual(quality["requested"], ["600001", "600002"])
        self.assertEqual(quality["partition_decision"]["eligible_partitions"],
                         ["600001", "600002"])
        applied = hooks._apply_buy_data_disposition(st, legacy, bars)
        self.assertEqual(applied["decision"], "continue_complete")
        self.assertNotIn("partition_protocol_parity_failed", applied["blocking_global"])

    def test_single_whitelist_invalid_plus_valid_isolates(self):
        st = self._status(["600001", "688130"], ["600001"],
                          invalid={"688130": ["vwap_out_of_range"]},
                          invalid_row_counts={"688130": 1})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "continue_with_isolation")
        self.assertEqual(res["reason"], "none")
        self.assertEqual(res["isolated"], {"688130": ["vwap_out_of_range"]})
        self.assertEqual(res["eligible_codes"], ["600001"])
        self.assertEqual(res["blocking_invalid"], {})
        self.assertEqual(res["blocking_global"], [])

    def test_multiple_whitelist_invalid_codes_isolated_individually(self):
        st = self._status(
            ["600001", "688130", "688131"], ["600001"],
            invalid={"688130": ["vwap_out_of_range"],
                     "688131": ["ohlc_not_positive", "non_finite:amount"]},
            invalid_row_counts={"688130": 1, "688131": 1})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "continue_with_isolation")
        self.assertEqual(set(res["isolated"]), {"688130", "688131"})
        self.assertEqual(res["eligible_codes"], ["600001"])
        self.assertEqual(res["blocking_global"], [])

    def test_whitelist_invalid_with_missing_blocks(self):
        st = self._status(["600001", "688130", "603183"], ["600001"],
                          invalid={"688130": ["vwap_out_of_range"]},
                          invalid_row_counts={"688130": 1},
                          missing=["603183"])
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_incomplete")
        self.assertEqual(res["isolated"], {})
        self.assertEqual(res["eligible_codes"], [])
        self.assertIn("missing_bars:603183", res["blocking_global"])

    def test_whitelist_invalid_with_time_error_blocks(self):
        st = self._status(["600001", "688130"], ["600001"],
                          invalid={"688130": ["vwap_out_of_range", "stale_date"]},
                          invalid_row_counts={"688130": 1})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertIn("688130", res["blocking_invalid"])
        self.assertEqual(res["isolated"], {})

    def test_whitelist_invalid_with_duplicate_blocks(self):
        st = self._status(["600001", "600002", "688130"], ["600001"],
                          invalid={"600002": ["duplicate_rows"],
                                   "688130": ["vwap_out_of_range"]},
                          duplicates=["600002"],
                          invalid_row_counts={"688130": 1, "600002": 2})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertIn("600002", res["blocking_invalid"])
        self.assertEqual(res["isolated"], {})

    def test_whitelist_invalid_with_missing_field_blocks(self):
        st = self._status(["600001", "688130"], ["600001"],
                          invalid={"688130": ["missing_field:high"]},
                          invalid_row_counts={"688130": 1})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertIn("688130", res["blocking_invalid"])

    def test_whitelist_invalid_with_row_error_blocks(self):
        st = self._status(["600001", "688130"], ["600001"],
                          invalid={"688130": ["vwap_out_of_range"]},
                          invalid_row_counts={"688130": 1},
                          row_errors=[{"row_index": 2, "reason": "row_not_mapping"}])
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertIn("row_errors", res["blocking_global"])
        self.assertIn("row_error:row_not_mapping", res["blocking_global"])

    def test_all_candidates_whitelist_invalid_no_valid_bars_blocks_as_data_invalid(self):
        st = self._status(["688130"], [], invalid={"688130": ["vwap_out_of_range"]},
                          invalid_row_counts={"688130": 1})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertEqual(res["isolated"], {})
        self.assertEqual(res["eligible_codes"], [])
        self.assertIn("no_valid_bars", res["blocking_global"])

    def test_unregistered_new_reason_blocks_and_prefix_requires_numeric_field(self):
        for reasons in (["brand_new_reason"], ["non_numeric:eob"], ["non_finite:foo"]):
            with self.subTest(reasons=reasons):
                st = self._status(["600001", "688130"], ["600001"],
                                  invalid={"688130": reasons},
                                  invalid_row_counts={"688130": 1})
                res = hooks.classify_buy_data_disposition(st)
                self.assertEqual(res["decision"], "block")
                self.assertEqual(res["reason"], "data_invalid")
                self.assertIn("688130", res["blocking_invalid"])

    def test_historical_anomaly_fully_recovered_is_not_blocked(self):
        st = self._status(["600001", "688130"], ["600001", "688130"],
                          invalid={}, row_errors=[],
                          errors=[{"error": "timeout"}], had_failure=True,
                          blocking_row_errors=[])
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "continue_complete")
        self.assertEqual(res["reason"], "none")
        self.assertEqual(res["isolated"], {})
        self.assertEqual(res["eligible_codes"], ["600001", "688130"])
        self.assertEqual(res["blocking_global"], [])

    def test_historical_row_errors_without_blocking_flag_are_recovered(self):
        st = self._status(["600001"], ["600001"],
                          row_errors=[{"reason": "invalid_dataframe"}],
                          blocking_row_errors=[], had_failure=True)
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "continue_complete")
        self.assertEqual(res["blocking_global"], [])

    def test_whitelist_requires_unique_target_row_metadata(self):
        st = self._status(["600001", "688130"], ["600001"],
                          invalid={"688130": ["vwap_out_of_range"]},
                          invalid_row_counts={"688130": 2})
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_invalid")
        self.assertIn("target_row_not_unique", res["blocking_invalid"]["688130"])

    def test_missing_or_invalid_unique_target_row_proof_blocks(self):
        base = {"requested": ["600001", "688130"], "requested_count": 2,
                "valid": ["600001"], "valid_count": 1,
                "incomplete": ["688130"], "missing": [],
                "invalid": {"688130": ["vwap_out_of_range"]},
                "duplicates": [], "row_errors": [], "errors": []}
        cases = [
            ("field_missing", {}),
            ("counts_none", {"invalid_row_counts": None}),
            ("code_missing", {"invalid_row_counts": {"600999": 1}}),
            ("value_none", {"invalid_row_counts": {"688130": None}}),
            ("value_string", {"invalid_row_counts": {"688130": "1"}}),
            ("value_bool", {"invalid_row_counts": {"688130": True}}),
        ]
        for label, extra in cases:
            with self.subTest(case=label):
                st = dict(base, **extra)
                res = hooks.classify_buy_data_disposition(st)
                self.assertEqual(res["decision"], "block")
                self.assertEqual(res["isolated"], {})
                self.assertEqual(res["eligible_codes"], [])
                self.assertIn("unique_target_row_unproven",
                              res["blocking_invalid"]["688130"])
        for value in (0, 2, 1.5, float("nan")):
            with self.subTest(value=value):
                st = dict(base, invalid_row_counts={"688130": value})
                res = hooks.classify_buy_data_disposition(st)
                self.assertEqual(res["decision"], "block")
                self.assertEqual(res["isolated"], {})
                self.assertIn("target_row_not_unique",
                              res["blocking_invalid"]["688130"])
        ok = dict(base, invalid_row_counts={"688130": 1})
        res = hooks.classify_buy_data_disposition(ok)
        self.assertEqual(res["decision"], "continue_with_isolation")
        self.assertEqual(res["blocking_global"], [])

    def test_budget_exhausted_with_whitelist_invalid_must_block(self):
        st = self._status(
            ["600001", "688130"], ["600001"],
            invalid={"688130": ["vwap_out_of_range"]},
            invalid_row_counts={"688130": 1},
            stop_reason="time_budget")
        res = hooks.classify_buy_data_disposition(st)
        self.assertEqual(res["decision"], "block")
        self.assertEqual(res["reason"], "data_incomplete")
        self.assertEqual(res["isolated"], {})
        self.assertEqual(res["eligible_codes"], [])
        self.assertIn("stop_reason:time_budget", res["blocking_global"])

    def test_unexplained_incomplete_and_set_conflicts_block(self):
        base = self._status(
            ["600001", "688130"], ["600001"],
            invalid={"688130": ["vwap_out_of_range"]},
            invalid_row_counts={"688130": 1})
        cases = {
            "unknown_incomplete": dict(
                base, incomplete=["688130", "600002"]),
            "incomplete_but_valid": dict(
                base, incomplete=["688130", "600001"]),
            "missing_but_valid": dict(
                base, incomplete=["688130"], missing=["600001"]),
            "missing_but_invalid": dict(
                base, incomplete=["688130"], missing=["688130"]),
            "unexpected_missing": dict(
                base, incomplete=["688130"], missing=["600002"]),
            "unexpected_valid": dict(base, valid=["600001", "600002"]),
        }
        for label, st in cases.items():
            with self.subTest(case=label):
                res = hooks.classify_buy_data_disposition(st)
                self.assertEqual(res["decision"], "block")
                self.assertEqual(res["reason"], "data_invalid")
                self.assertEqual(res["isolated"], {})
                self.assertEqual(res["eligible_codes"], [])
                self.assertTrue(res["blocking_global"])


class TestOscBuyUnifiedDataQuality(unittest.TestCase):
    """统一 DataBatch 投影必须与既有严格处置一致，且只留质量元数据。"""

    @staticmethod
    def _status(**changes):
        status = {
            "requested": ["600001", "688130"], "requested_count": 2,
            "valid": ["600001"], "valid_count": 1,
            "incomplete": ["688130"], "missing": [],
            "invalid": {"688130": ["vwap_out_of_range"]},
            "invalid_row_counts": {"688130": 1},
            "duplicates": [], "row_errors": [], "errors": [],
            "attempts": 2, "window": {"frequency": "1800s"},
        }
        status.update(changes)
        return status

    def test_whitelist_isolation_projects_to_same_eligible_partition(self):
        status = self._status()
        result = hooks._apply_buy_data_disposition(status, bars={"600001": {"close": 11.0}})
        self.assertEqual(result["decision"], "continue_with_isolation")
        quality = status["data_quality"]
        self.assertTrue(quality["protocol_parity"])
        self.assertEqual(quality["dataset_id"], "market.equity_intraday")
        self.assertEqual(quality["partition_decision"]["disposition"],
                         "continue_with_isolation")
        self.assertEqual(quality["partition_decision"]["eligible_partitions"], ["600001"])
        self.assertEqual(set(quality["partition_decision"]["isolated"]), {"688130"})
        self.assertNotIn("values", quality, "质量留痕不得复制整批行情")
        json.dumps(status, ensure_ascii=False, allow_nan=False)

    def test_unproven_missing_and_budget_exhaustion_stay_globally_blocked(self):
        cases = (
            self._status(invalid={}, invalid_row_counts={}, missing=["688130"]),
            self._status(stop_reason="time_budget"),
        )
        for status in cases:
            with self.subTest(status=status):
                result = hooks._apply_buy_data_disposition(
                    status, bars={"600001": {"close": 11.0}})
                quality = status["data_quality"]
                self.assertEqual(result["decision"], "block")
                self.assertTrue(quality["protocol_parity"])
                self.assertEqual(quality["partition_decision"]["disposition"], "block")
                self.assertEqual(quality["partition_decision"]["eligible_partitions"], [])
                self.assertEqual(quality["final_disposition"], "block")

    def test_protocol_disagreement_forces_zero_eligible_even_if_legacy_would_continue(self):
        status = self._status()
        with mock.patch.object(hooks, "_buy_data_quality_projection",
                               return_value=({"schema": "data-batch/v1"}, False)):
            result = hooks._apply_buy_data_disposition(
                status, bars={"600001": {"close": 11.0}})
        self.assertEqual(result["decision"], "block")
        self.assertEqual(result["reason"], "data_invalid")
        self.assertEqual(result["eligible_codes"], [])
        self.assertIn("partition_protocol_parity_failed", result["blocking_global"])
        self.assertEqual(status["data_quality"]["final_disposition"], "block")


class TestOscBuyDataIsolationIntegration(unittest.TestCase):
    """C. try_buy() 集成（任务书 3.2／3.3／4.2／5）。"""

    def setUp(self):
        hooks.reset_day(DAY)
        self.addCleanup(hooks.reset_day, DAY)
        self._gate = mock.patch.object(
            hooks, "_board_buy_candidates",
            side_effect=lambda context, codes, now: {
                "allowed": list(codes), "blocked": [], "unavailable": []})
        self._gate.start()
        self.addCleanup(self._gate.stop)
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

    def _history(self, bad, missing=(), bad_kwargs=None):
        bad_kwargs = bad_kwargs or {"amount": 99000.0}

        def history(**kwargs):
            rows = []
            for sym in kwargs["symbol"]:
                code = str(sym).split(".")[-1]
                if code == bad:
                    rows.append(_row(sym, **bad_kwargs))
                elif code in missing:
                    continue
                else:
                    rows.append(_row(sym))
            return pd.DataFrame(rows)
        return history

    def test_12_21_shape_isolates_688130_and_executor_sees_only_valid(self):
        bad, good1, good2, good3 = "688130", "600001", "600002", "600003"
        codes = (bad, good1, good2, good3)
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad), {"osc_buy_data_retry_sleep_sec": 0.0})
            self._candidates(codes)
            calls = []
            real_run = hooks.executor.run_buy_exec

            def recording_exec(gateway, date, **kwargs):
                calls.append(kwargs)
                return real_run(gateway, date, **kwargs)

            with mock.patch.object(hooks.executor, "run_buy_exec",
                                   side_effect=recording_exec):
                placed = hooks.try_buy(rt, None, NOW)
            self.assertEqual(len(calls), 1)
            self.assertEqual(set(calls[0]["bars"]), {good1, good2, good3})
            self.assertEqual(set(calls[0]["prev_close"]), {good1, good2, good3})
            self.assertEqual(set(calls[0]["ma20"]), {good1, good2, good3})
            self.assertEqual(set(calls[0]["board"]), {good1, good2, good3})
            self.assertNotIn(bad, calls[0]["names"])
            self.assertNotIn(bad, calls[0]["bars"])
            self.assertGreaterEqual(placed, 1)

            fills = _read_json(td, "fills_%s.json" % DAY)
            report = _read_json(td, "exec_report_%s.json" % DAY)
            state = _read_json(td, "day_state_%s.json" % DAY)
            for bucket in ("picks", "spares", "buys"):
                self.assertNotIn(bad, [r.get("code") for r in fills[bucket]])
            self.assertNotIn(bad, [r.get("code") for r in state["pending"]])
            self.assertNotIn(bad, [r.get("code") for r in state["spares"]])
            self.assertNotIn(bad, [o[0] for o in rt.gw.placed])
            self.assertEqual(report["summary"], fills["summary"])
            status = fills["summary"]["data_status"]
            self.assertEqual(status["isolated"], {bad: ["vwap_out_of_range"]})
            self.assertEqual(status["isolated_count"], 1)
            self.assertEqual(status["disposition"], "continue_with_isolation")
            self.assertEqual(status["disposition_reason"], "none")
            self.assertEqual(status["blocking_global"], [])
            self.assertEqual(status["blocking_invalid"], {})
            self.assertEqual(set(status["eligible_codes"]), {good1, good2, good3})
            self.assertTrue(status["invalid_evidence"][bad])
            self.assertTrue(status["evidence"])
            self.assertTrue(state["buy_done"])

            audits = [a for a in rt.audits if a.get("event") == "osc_buy_data"]
            self.assertEqual(len(audits), 1)
            self.assertEqual(audits[0]["data_status"]["isolated"],
                             {bad: ["vwap_out_of_range"]})
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(
                encoding="utf-8"))
            self.assertEqual(len(sample["candidates"]), 4)
            self.assertEqual(set(sample["bars"]), {good1, good2, good3})
            self.assertFalse(sample["coverage"]["complete"])
            self.assertEqual(sample["isolated"], {bad: ["vwap_out_of_range"]})
            self.assertEqual(sample["isolated_count"], 1)
            self.assertEqual(sample["disposition"], "continue_with_isolation")
            self.assertEqual(sample["disposition_reason"], "none")
            self.assertEqual(set(sample["eligible_codes"]), {good1, good2, good3})

            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_isolated"])
            detail = json.loads(rt.risks[0]["detail"])
            self.assertEqual(detail["candidates"], 4)
            self.assertEqual(detail["valid"], 3)
            self.assertEqual(detail["isolated_count"], 1)
            self.assertEqual(detail["isolated"], {bad: ["vwap_out_of_range"]})
            self.assertEqual(detail["disposition"], "continue_with_isolation")
            self.assertIsNone(detail["skip_reason"])

    def test_12_24_600807_missing_bars_isolated_without_global_lock(self):
        missing, good = "600807", "600001"
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history("", missing=(missing,)),
                     {"osc_buy_data_retry_sleep_sec": 0.0})
            self._candidates((missing, good))
            calls = []

            def fake_exec(gateway, date, **kwargs):
                calls.append(kwargs)
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks", data_status=kwargs.get("data_status"))

            with mock.patch.object(hooks.executor, "run_buy_exec", side_effect=fake_exec):
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            self.assertEqual(len(calls), 1)
            self.assertEqual(set(calls[0]["bars"]), {good})
            status = calls[0]["data_status"]
            self.assertEqual(status["disposition"], "continue_with_isolation")
            self.assertEqual(status["isolated"],
                             {missing: ["missing_bars_after_targeted_retry"]})
            self.assertEqual(status["blocking_global"], [])
            self.assertEqual(status["eligible_codes"], [good])
            self.assertTrue(status["data_quality"]["protocol_parity"])
            decision = status["data_quality"]["partition_decision"]
            self.assertEqual(decision["eligible_partitions"], [good])
            self.assertIn(missing, decision["isolated"])
            self.assertEqual(decision["isolated"][missing][0]["reason"], "missing_partition")
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(
                encoding="utf-8"))
            self.assertFalse(sample["coverage"]["complete"],
                             "隔离继续不得把 600807 缺棒洗成全池完整")
            self.assertEqual(sample["coverage"]["missing_bars"], [missing])
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_isolated"])
            self.assertEqual(rt.gw.placed, [])

    def test_budget_exhausted_real_fetch_status_blocks(self):
        bad, good = "688130", "600001"

        class Clock:
            value = 0.0

            def __call__(self):
                return self.value

            def sleep(self, sec):
                self.value += sec

        clock = Clock()

        def history(**kwargs):
            clock.value += 6.0  # 首轮后时钟越过 budget=5.0
            rows = []
            for sym in kwargs["symbol"]:
                code = str(sym).split(".")[-1]
                rows.append(_row(sym, amount=99000.0) if code == bad else _row(sym))
            return pd.DataFrame(rows)

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history, {
                "osc_buy_data_retry_rounds": 2,
                "osc_buy_data_retry_sleep_sec": 0.0,
                "osc_buy_data_time_budget_sec": 5.0,
            })
            bars, status = hooks.fetch_10am_bars(
                rt, [bad, good], NOW, monotonic=clock, sleep_fn=clock.sleep)
        self.assertEqual(set(bars), {good})
        self.assertEqual(status["stop_reason"], "time_budget")
        self.assertEqual(status["invalid"], {bad: ["vwap_out_of_range"]})
        self.assertEqual(status["invalid_row_counts"], {bad: 1})
        self.assertEqual(status["disposition"], "block")
        self.assertEqual(status["disposition_reason"], "data_incomplete")
        self.assertEqual(status["isolated"], {})
        self.assertEqual(status["isolated_count"], 0)
        self.assertIn("stop_reason:time_budget", status["blocking_global"])
        json.dumps(status, ensure_ascii=False, allow_nan=False)

    def test_budget_exhausted_try_buy_zero_orders(self):
        bad, good = "688130", "600001"

        class Clock:
            value = 0.0

            def __call__(self):
                return self.value

        clock = Clock()

        def history(**kwargs):
            clock.value += 6.0
            rows = []
            for sym in kwargs["symbol"]:
                code = str(sym).split(".")[-1]
                rows.append(_row(sym, amount=99000.0) if code == bad else _row(sym))
            return pd.DataFrame(rows)

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history, {
                "osc_buy_data_retry_rounds": 2,
                "osc_buy_data_retry_sleep_sec": 0.0,
                "osc_buy_data_time_budget_sec": 5.0,
            })
            self._candidates((bad, good))
            with mock.patch.object(hooks._time, "monotonic",
                                   side_effect=lambda: clock.value), \
                    mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "data_incomplete")
            status = fills["summary"]["data_status"]
            self.assertEqual(status["stop_reason"], "time_budget")
            self.assertEqual(status["disposition"], "block")
            self.assertEqual(status["disposition_reason"], "data_incomplete")
            self.assertEqual(status["isolated"], {})
            self.assertIn("stop_reason:time_budget", status["blocking_global"])
            self.assertEqual(rt.gw.placed, [])
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_failure"])

    def test_12_16_shape_white_invalid_plus_missing_stays_zero_orders(self):
        bad, missing, good = "688130", "603183", "600001"
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad, missing=(missing,)),
                     {"osc_buy_data_retry_sleep_sec": 0.0})
            self._candidates((bad, missing, good))
            with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "data_incomplete")
            status = fills["summary"]["data_status"]
            self.assertEqual(status["disposition"], "block")
            self.assertEqual(status["disposition_reason"], "data_incomplete")
            self.assertEqual(status["isolated"], {})
            self.assertEqual(status["isolated_count"], 0)
            self.assertEqual(status["isolatable"], {bad: ["vwap_out_of_range"]})
            self.assertIn("missing_bars:" + missing, status["blocking_global"])
            self.assertTrue(status["invalid_evidence"][bad])
            self.assertEqual(rt.gw.placed, [])
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_failure"])
            sample = json.loads(Path(td, "gate_samples", DAY + ".json").read_text(
                encoding="utf-8"))
            self.assertFalse(sample["coverage"]["complete"])
            self.assertEqual(sample["disposition"], "block")
            self.assertEqual(sample["disposition_reason"], "data_incomplete")

    def test_non_whitelist_invalid_shapes_keep_executor_uncalled(self):
        cases = {
            "stale_date": {"eob": NOW - dt.timedelta(days=1)},
            "eob_not_1000": {"eob": NOW.replace(hour=9, minute=59)},
            "missing_field": {"__missing__": "high"},
            "duplicate_rows": {"__duplicate__": True},
            "row_error": {"__extra_row__": True},
        }
        for label, spec in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td:
                hooks.reset_day(DAY)
                bad, good = "600009", "600001"
                if label == "row_error":
                    codes = (good,)
                    bad_kwargs = None
                else:
                    codes = (good, bad)
                    bad_kwargs = spec
                with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                    if label == "duplicate_rows":
                        def history(**kwargs):
                            rows = []
                            for sym in kwargs["symbol"]:
                                code = str(sym).split(".")[-1]
                                if code == good:
                                    rows.append(_row(sym))
                                else:
                                    rows.append(_row(sym, close=11.5))
                                    rows.append(_row(sym, close=11.6, amount=11600.0))
                            return pd.DataFrame(rows)
                    elif label == "row_error":
                        def history(**kwargs):
                            rows = [_row(sym) for sym in kwargs["symbol"]]
                            rows.append(_row(_symbol("999999")))  # 非请求集坏行
                            return pd.DataFrame(rows)
                    elif label == "missing_field":
                        def history(**kwargs):
                            rows = []
                            for sym in kwargs["symbol"]:
                                r = _row(sym)
                                # 整个 high 字段缺失（DataFrame 列不存在）；
                                # 不能只把格值 NaN 化——显式 NaN 属 non_finite 白名单。
                                r.pop("high")
                                rows.append(r)
                            return pd.DataFrame(rows)
                    else:
                        history = self._history(bad, bad_kwargs=bad_kwargs)
                    rt = _RT(td, history, {"osc_buy_data_retry_rounds": 0})
                    self._candidates(codes)
                    self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
                run.assert_not_called()
                fills = _read_json(td, "fills_%s.json" % DAY)
                self.assertEqual(fills["note"], "data_invalid", label)
                self.assertEqual(fills["summary"]["data_status"]["disposition"], "block")
                self.assertEqual(fills["summary"]["data_status"]["isolated"], {})
                self.assertEqual(rt.gw.placed, [])

    def test_all_whitelist_invalid_no_valid_bars_is_data_invalid_not_no_picks(self):
        bad = "688130"
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad), {"osc_buy_data_retry_rounds": 0})
            self._candidates((bad,))
            with mock.patch.object(hooks.executor, "run_buy_exec") as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_not_called()
            fills, _, _ = _assert_zero_artifacts(self, td, "data_invalid")
            status = fills["summary"]["data_status"]
            self.assertEqual(status["disposition"], "block")
            self.assertEqual(status["disposition_reason"], "data_invalid")
            self.assertEqual(status["isolated"], {})
            self.assertEqual(status["isolatable"], {bad: ["vwap_out_of_range"]})
            self.assertIn("no_valid_bars", status["blocking_global"])
            self.assertNotEqual(fills["note"], "no_picks")

    def test_isolation_continue_same_bar_and_restart_never_refetch_or_reorder(self):
        bad, good = "688130", "600001"
        codes = (bad, good)
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad), {"osc_buy_data_retry_sleep_sec": 0.0})
            self._candidates(codes)
            calls = []

            def fake_exec(gateway, date, **kwargs):
                calls.append(kwargs)
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks")

            with mock.patch.object(hooks.executor, "run_buy_exec", side_effect=fake_exec):
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
                fetch_calls = len(rt.calls)
                self.assertEqual(len(calls), 1)
                hooks._STATE["prepare"] = True
                hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=1), DAY,
                             (NOW + dt.timedelta(minutes=1)).time())
                self.assertEqual(len(calls), 1)
                self.assertEqual(len(rt.calls), fetch_calls)
                # 模拟进程重启，仅保留磁盘状态。
                hooks.reset_day(DAY)
                self._candidates(codes)
                hooks._STATE["prepare"] = True
                hooks.on_bar(rt, None, NOW + dt.timedelta(minutes=2), DAY,
                             (NOW + dt.timedelta(minutes=2)).time())
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(rt.calls), fetch_calls)
            self.assertEqual(rt.gw.placed, [])
            self.assertTrue(hooks._STATE["buy_done"])

    def test_day_state_persist_failure_on_isolation_continue_keeps_warning(self):
        bad, good = "688130", "600001"
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad), {"osc_buy_data_retry_rounds": 0})
            self._candidates((bad, good))

            def fake_exec(gateway, date, **kwargs):
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks",
                                       data_status=kwargs.get("data_status"))

            with mock.patch.object(hooks.executor, "run_buy_exec", side_effect=fake_exec), \
                    mock.patch.object(hooks, "save_day_state", return_value=False):
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            self.assertFalse(Path(td, "day_state_%s.json" % DAY).exists())
            kinds = [r["kind"] for r in rt.risks]
            self.assertIn("osc_buy_data_isolated", kinds)
            self.assertIn("osc_day_state_persist_failed", kinds)
            warn = next(r for r in rt.risks if r["kind"] == "osc_day_state_persist_failed")
            self.assertIn("重启防重无保证", warn["detail"])
            fills = _read_json(td, "fills_%s.json" % DAY)
            self.assertEqual(fills["summary"]["data_status"]["disposition"],
                             "continue_with_isolation")

    def test_gate_sample_failure_does_not_change_isolation_disposition(self):
        bad, good = "688130", "600001"
        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, self._history(bad), {"osc_buy_data_retry_rounds": 0})
            self._candidates((bad, good))
            def fake_exec(gateway, date, **kwargs):
                return ex._write_fills(date, "live", NOW.isoformat(), [], [],
                                       gateway.get_cash(), 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks",
                                       data_status=kwargs.get("data_status"))

            with mock.patch.object(hooks, "_persist_gate_sample",
                                   side_effect=OSError("snapshot disk offline")), \
                    mock.patch.object(hooks.executor, "run_buy_exec",
                                      side_effect=fake_exec) as run:
                self.assertEqual(hooks.try_buy(rt, None, NOW), 0)
            run.assert_called_once()
            fills = _read_json(td, "fills_%s.json" % DAY)
            status = fills["summary"]["data_status"]
            self.assertEqual(status["disposition"], "continue_with_isolation")
            self.assertEqual(status["isolated"], {bad: ["vwap_out_of_range"]})
            self.assertEqual([r["kind"] for r in rt.risks], ["osc_buy_data_isolated"])

    def test_early_whitelist_invalid_recovered_emits_recovered_not_isolated(self):
        bad, other = "600001", "600002"
        rounds = {"n": 0}

        def history(**kwargs):
            rounds["n"] += 1
            rows = []
            for sym in kwargs["symbol"]:
                code = str(sym).split(".")[-1]
                if rounds["n"] == 1 and code == bad:
                    rows.append(_row(sym, amount=99000.0))
                else:
                    rows.append(_row(sym))
            return pd.DataFrame(rows)

        with tempfile.TemporaryDirectory() as td:
            rt = _RT(td, history, {"osc_buy_data_retry_rounds": 1})
            self._candidates((bad, other))
            with mock.patch.object(hooks.executor, "run_buy_exec",
                                   return_value=ex._write_fills(
                                       DAY, "live", NOW.isoformat(), [], [],
                                       1000000.0, 0.0, dict(ex.DEFAULTS), td,
                                       note="no_picks")) as run:
                hooks.try_buy(rt, None, NOW)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(set(run.call_args.kwargs["bars"]), {bad, other})
            self.assertEqual([r["kind"] for r in rt.risks],
                             ["osc_buy_data_recovered"])
            status = next(a["data_status"] for a in rt.audits
                          if a.get("event") == "osc_buy_data")
            self.assertEqual(status["disposition"], "continue_complete")
            self.assertEqual(status["isolated"], {})
            self.assertIn(bad, status["invalid_history"])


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

    def _iso_rec(self, incident="2026-12-21T10:00:00"):
        return {"event": "risk", "time": incident, "code": "",
                "kind": "osc_buy_data_isolated",
                "detail": json.dumps({
                    "incident": incident, "candidates": 359, "valid": 358,
                    "retry_rounds": 2, "attempts": 3, "source": "gm.history",
                    "backup": "not_qualified",
                    "isolated": {"688130": ["vwap_out_of_range"]},
                    "isolated_count": 1,
                    "disposition": "continue_with_isolation",
                    "skip_reason": None}, ensure_ascii=False)}

    def test_isolation_card_title_level_content_and_not_recovery_or_zero_orders(self):
        rec = self._iso_rec()
        with mock.patch.object(self.watcher, "_push", return_value=True) as send:
            self.assertTrue(self.watcher.handle_event(rec))
        title, body, level = send.call_args.args
        self.assertIn("隔离", title)
        self.assertNotIn("恢复", title)
        self.assertNotIn("故障", title)
        self.assertEqual(level, "orange")
        for text in ("候选数：359", "有效数：358", "隔离数：1",
                     "688130（vwap_out_of_range）", "重试次数：2 轮",
                     "GM 请求 3 次", "来源：gm.history", "最终处置：",
                     "异常股票已禁止入场，其余合法候选继续；原始数据仍不完整。"):
            self.assertIn(text, body)
        self.assertNotIn("零委托", body)
        self.assertNotIn("数据完整，继续既有买侧筛选/执行", body)
        self.assertNotIn("数据恢复", body)

    def test_isolation_card_dedup_failed_retry_and_kind_isolation(self):
        iso = self._iso_rec("2026-12-21T10:00:03")
        fail = self._rec("osc_buy_data_failure", "2026-12-21T10:00:03")
        with mock.patch.object(self.watcher, "_push", return_value=True) as send:
            self.assertTrue(self.watcher.handle_event(iso))
            self.assertFalse(self.watcher.handle_event(iso), "同 incident 隔离卡只推一次")
            self.assertTrue(self.watcher.handle_event(fail), "不同 kind 不得互相去重")
        self.assertEqual(send.call_count, 2)
        # 发送失败不写防重，允许重试。
        self.watcher._seen_signals.clear()
        self.watcher._last_push.clear()
        rec = self._iso_rec("2026-12-21T10:00:04")
        with mock.patch.object(self.watcher, "_push", side_effect=[False, True]) as send:
            self.assertFalse(self.watcher.handle_event(rec))
            self.assertTrue(self.watcher.handle_event(rec))
        self.assertEqual(send.call_count, 2)

    def test_failed_send_is_not_deduped_and_can_retry(self):
        rec = self._rec("osc_buy_data_failure", "2026-12-02T10:00:01")
        with mock.patch.object(self.watcher, "_push", side_effect=[False, True]) as send:
            self.assertFalse(self.watcher.handle_event(rec))
            self.assertTrue(self.watcher.handle_event(rec))
        self.assertEqual(send.call_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
