# -*- coding: utf-8 -*-
"""指数日线「东财兜底」单测（2026-11-18，全离线）。

背景（owner 截图报错）：「盘中状态 → 成交量图不可用：指数日线不可得(sh000001)」。
成因：腾讯 `fqkline`（ifzq / web.ifzq 两主机）被 WAF 统一回 **HTTP 501**，而 GM 终端间歇性
`1001 无法连接到终端服务` ⇒ 指数日线两个源同时不可得。东财 `push2his` 仍可用且**带真实成交额**
（上证单腿 ~6.5e11 元，能过 `_hs_daily_from_frames` 的 1e10 量级校验）。

钉住两条契约：
  A. `em_index.index_daily_em` 能把东财 klines 解析成 [date/open/high/low/close/volume/amount]；
  B. `MarketDataFacade.index_daily` 在 GM 不可用 + 腾讯返回空帧时，落到东财并标 source=eastmoney。

运行：python -m pytest tests/phase3/test_index_daily_em_fallback.py -q
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(
    __import__("os").path.dirname(__import__("os").path.abspath(__file__)))))

from core.market_data import em_index  # noqa: E402
from core.market_data.facade import MarketDataFacade  # noqa: E402


class _FakeResp:
    status_code = 200

    def __init__(self, payload: str):
        self.content = payload.encode("utf-8")
        self.text = payload


_EM_JSON = ('{"data":{"klines":["2026-11-17,3580.00,3590.00,3595.00,3570.00,410000000,648000000000.00",'
            '"2026-11-18,3596.55,3587.83,3596.55,3560.45,423934832,650231688071.30"]}}')


class TestEmIndexParse(unittest.TestCase):
    def test_parse_klines_to_frame(self):
        with mock.patch.object(em_index, "pooled_get", return_value=_EM_JSON) as pg:
            df = em_index.index_daily_em("sh000001", days=10, end_date="2026-11-18")
        pg.assert_called_once()
        self.assertEqual(list(df.columns), em_index._COLS)
        self.assertEqual(len(df), 2)
        self.assertEqual(df["date"].iloc[-1], "2026-11-18")
        self.assertAlmostEqual(df["amount"].iloc[-1], 650231688071.30, places=2)
        self.assertEqual(df.attrs.get("source"), "eastmoney")

    def test_bad_symbol_or_failure_returns_empty(self):
        self.assertTrue(em_index.index_daily_em("000001").empty)
        with mock.patch.object(em_index, "pooled_get", side_effect=RuntimeError("boom")):
            self.assertTrue(em_index.index_daily_em("sh000001").empty)


class TestFacadeFallback(unittest.TestCase):
    def test_gm_down_tencent_empty_falls_to_em(self):
        prov = MarketDataFacade()
        em_df = pd.DataFrame([{"date": "2026-11-18", "open": 1, "high": 2, "low": 0.5,
                               "close": 1.5, "volume": 1e8, "amount": 6.5e11}],
                             columns=em_index._COLS)
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily",
                                  return_value=pd.DataFrame(columns=["date", "amount"])), \
                mock.patch.object(em_index, "index_daily_em", return_value=em_df):
            df = prov.index_daily("sh000001", days=10, end_date="2026-11-18")
        self.assertEqual(df.attrs.get("source"), "eastmoney")
        self.assertEqual(len(df), 1)

    @staticmethod
    def _row(date="2026-11-18", close=3587.83, volume=423934832, amount=650231688071.30):
        return {"date": date, "open": close - 1, "high": close + 2, "low": close - 3,
                "close": close, "volume": volume, "amount": amount}

    def test_stale_nonempty_tencent_falls_to_em_in_strict_mode(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()  # 避免参数求值时访问 None.index_daily
        stale = pd.DataFrame([self._row(date="2026-11-17")])
        fresh = pd.DataFrame([self._row()])
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=stale), \
                mock.patch.object(em_index, "index_daily_em", return_value=fresh) as em:
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        em.assert_called_once()
        self.assertEqual(df.attrs.get("source"), "eastmoney")
        self.assertEqual(df["date"].iloc[-1], "2026-11-18")

    def test_zero_volume_placeholder_falls_to_em(self):
        prov = MarketDataFacade()
        placeholder = pd.DataFrame([self._row(close=2189.82, volume=0, amount=0)])
        placeholder[["open", "high", "low"]] = 2189.82
        fresh = pd.DataFrame([self._row()])
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=placeholder), \
                mock.patch.object(em_index, "index_daily_em", return_value=fresh):
            df = prov.index_daily("sz399006", days=10, end_date="2026-11-18", require_date=True)
        self.assertEqual(df.attrs.get("source"), "eastmoney")

    def test_tencent_amount_equals_volume_falls_to_em_in_strict_mode(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()
        fake_amt = pd.DataFrame([dict(self._row(amount=423934832))])
        fresh = pd.DataFrame([self._row()])
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=fake_amt), \
                mock.patch.object(em_index, "index_daily_em", return_value=fresh) as em:
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        em.assert_called_once()
        self.assertEqual(df.attrs.get("source"), "eastmoney")
        self.assertAlmostEqual(float(df["amount"].iloc[-1]), 650231688071.30, places=2)

    def test_tencent_fake_amount_falls_to_quote_crosscheck_when_em_unavailable(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()
        fake = pd.DataFrame([dict(self._row(amount=423934832))])
        bar = dict(self._row(amount=650231688071.30))
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=fake), \
                mock.patch.object(em_index, "index_daily_em", return_value=pd.DataFrame()), \
                mock.patch("core.market_data.tencent_provider.quote_daily_bar", return_value=bar):
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        self.assertAlmostEqual(float(df["amount"].iloc[-1]), 650231688071.30, places=2)
        self.assertEqual(df.attrs.get("amount_crosscheck"), "tencent_quote")
        self.assertTrue(prov._index_amount_complete(df, "2026-11-18"))

    def test_quote_amount_supplement_handles_int64_amount_dtype(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()
        fake = pd.DataFrame([dict(self._row(amount=423934832))])
        fake["amount"] = fake["amount"].astype("int64")
        fake["volume"] = fake["volume"].astype("int64")
        self.assertEqual(str(fake["amount"].dtype), "int64")
        bar = dict(self._row(amount=650231688071.30))
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=fake), \
                mock.patch.object(em_index, "index_daily_em", return_value=pd.DataFrame()), \
                mock.patch("core.market_data.tencent_provider.quote_daily_bar", return_value=bar):
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        self.assertAlmostEqual(float(df["amount"].iloc[-1]), 650231688071.30, places=2)
        self.assertTrue(prov._index_amount_complete(df, "2026-11-18"))
        self.assertTrue(prov._index_eod_valid(df, "2026-11-18"))

    def test_quote_crosscheck_failure_keeps_eod_invalid(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()
        fake = pd.DataFrame([dict(self._row(amount=423934832))])
        bad_bar = dict(self._row(amount=650231688071.30))
        bad_bar["close"] = 1.0
        with mock.patch.object(prov, "_gm_ok", return_value=False), \
                mock.patch.object(prov._tx, "index_daily", return_value=fake), \
                mock.patch.object(em_index, "index_daily_em", return_value=pd.DataFrame()), \
                mock.patch("core.market_data.tencent_provider.quote_daily_bar", return_value=bad_bar):
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        self.assertFalse(prov._index_amount_complete(df, "2026-11-18"))
        self.assertFalse(prov._index_eod_valid(df, "2026-11-18"))

    def test_gm_missing_target_cannot_short_circuit_backup(self):
        prov = MarketDataFacade()
        prov._gm = mock.Mock()  # 避免参数求值时访问 None.index_daily
        stale = pd.DataFrame([self._row(date="2026-11-17")])
        fresh = pd.DataFrame([self._row()])
        with mock.patch.object(prov, "_gm_ok", return_value=True), \
                mock.patch.object(prov, "_gm_call", return_value=stale), \
                mock.patch.object(prov, "_gm_ok_reset"), \
                mock.patch.object(prov._tx, "index_daily",
                                  return_value=pd.DataFrame(columns=em_index._COLS)), \
                mock.patch.object(em_index, "index_daily_em", return_value=fresh) as em:
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18", require_date=True)
        em.assert_called_once()
        self.assertEqual(df.attrs.get("source"), "eastmoney")

    def test_non_strict_historical_query_keeps_gm_previous_day(self):
        """昨收/历史接口允许自然停在上一交易日，不被严格目标日语义误伤。"""
        prov = MarketDataFacade()
        prov._gm = mock.Mock()
        previous = pd.DataFrame([self._row(date="2026-11-17")])
        with mock.patch.object(prov, "_gm_ok", return_value=True), \
                mock.patch.object(prov, "_gm_call", return_value=previous), \
                mock.patch.object(prov, "_gm_ok_reset"), \
                mock.patch.object(em_index, "index_daily_em") as em:
            df = prov.index_daily("sh000300", days=10, end_date="2026-11-18")
        em.assert_not_called()
        self.assertEqual(df.attrs.get("source"), "gm")


class TestIndexReturnIntegrity(unittest.TestCase):
    def test_zero_volume_placeholder_never_produces_alpha_benchmark(self):
        from scripts.equity_daily import index_ret
        placeholder = pd.DataFrame([
            {"date": "2026-11-26", "open": 2100, "high": 2120, "low": 2090,
             "close": 2110, "volume": 1e8, "amount": 2e11},
            {"date": "2026-11-27", "open": 2189.82, "high": 2189.82,
             "low": 2189.82, "close": 2189.82, "volume": 0, "amount": 0},
        ])
        ret, note = index_ret(placeholder, "2026-11-27")
        self.assertIsNone(ret)
        self.assertIn("benchmark_unverified", note)




class TestIndexCacheMerge(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cache_dir = Path(self._tmp.name)
        self.fp = self.cache_dir / "index_sh000300.json"
        self.fp.write_text(json.dumps({
            "rows": [
                {"date": "2026-12-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                 "volume": 100, "amount": 200, "src": "old"},
                {"date": "2026-12-16", "open": 1.5, "high": 2.5, "low": 1.2, "close": 2.0,
                 "volume": 150, "amount": 300},
            ],
            "saved_at": "old", "eod_verified": ["2026-12-16"],
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _df(self, rows):
        import pandas as pd
        return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume", "amount"])

    def _row(self, date="2026-12-22", close=4000.0, volume=1000, amount=5000.0):
        return {"date": date, "open": close - 1, "high": close + 2, "low": close - 3,
                "close": close, "volume": volume, "amount": amount}

    def test_merge_preserves_history_amount_and_eod_verified_only_explicit(self):
        from core.market_data import tencent_provider as TP
        df = self._df([
            {"date": "2026-12-16", "open": 1.5, "high": 2.6, "low": 1.2, "close": 2.5,
             "volume": 200, "amount": 999},
            self._row("2026-12-17", close=7.0),
            self._row("2026-12-22", close=8.0)])
        out = TP.merge_index_daily_cache("sh000300", df, source="eastmoney",
                                          eod_verified_dates=["2026-12-22"],
                                          end_date="2026-12-22", cache_dir=self.cache_dir)
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["written"])
        self.assertEqual(out["n_rows"], 4)
        self.assertEqual(out["n_added"], 2)
        self.assertEqual(out["n_updated"], 1)
        got = json.loads(self.fp.read_text(encoding="utf-8"))
        dates = [r["date"] for r in got["rows"]]
        self.assertEqual(dates, sorted(set(dates)))
        self.assertEqual(got["rows"][0]["date"], "2026-12-15")
        self.assertEqual(got["rows"][0]["amount"], 200)
        self.assertEqual(got["rows"][0]["src"], "old")
        # 2026-12-16 新值更新，但 eod_verified 保留；12-17 不是显式验证日，不登记
        self.assertEqual([r for r in got["rows"] if r["date"] == "2026-12-16"][0]["close"], 2.5)
        self.assertEqual(got["eod_verified"], ["2026-12-16", "2026-12-22"])
        self.assertEqual(got["source"], "eastmoney")
        self.assertEqual(got["forming"], [])
        self.assertTrue(got["saved_at"])

    def test_end_date_never_introduces_future_rows(self):
        from core.market_data import tencent_provider as TP
        df = self._df([self._row("2026-12-22", close=8.0),
                       self._row("2026-12-23", close=9.0)])
        out = TP.merge_index_daily_cache("sh000300", df, source="gm",
                                          end_date="2026-12-22", cache_dir=self.cache_dir)
        dates = [r["date"] for r in json.loads(self.fp.read_text(encoding="utf-8"))["rows"]]
        self.assertIn("2026-12-22", dates)
        self.assertNotIn("2026-12-23", dates)
        self.assertEqual(out["n_rejected"], 1)

    def test_placeholder_and_nonfinite_rows_not_written(self):
        from core.market_data import tencent_provider as TP
        bad = self._row("2026-12-22", close=4000.0, volume=0, amount=0)
        bad2 = self._row("2026-12-23", close=4000.0, volume=100, amount=100)
        bad2["close"] = float("nan")
        df = self._df([bad, bad2])
        out = TP.merge_index_daily_cache("sh000300", df, source="gm",
                                          end_date="2026-12-23", eod_verified_dates=["2026-12-22"],
                                          cache_dir=self.cache_dir)
        self.assertEqual(out["status"], "ok")  # 既有有效行保留
        self.assertEqual(out["n_added"], 0)
        self.assertEqual(out["n_rejected"], 2)
        got = json.loads(self.fp.read_text(encoding="utf-8"))
        self.assertNotIn("2026-12-22", [r["date"] for r in got["rows"]])
        self.assertNotIn("2026-12-22", got["eod_verified"])
        self.assertEqual(len(got["rows"]), 2)

    def test_fake_amount_never_overwrites_existing_real_amount(self):
        from core.market_data import tencent_provider as TP
        # 既有 12-16 行有真实 amount；新 df amount=volume 伪值不得覆盖
        df = self._df([self._row("2026-12-16", close=2.5, volume=150, amount=150)])
        df.loc[0, "high"] = 2.6
        df.loc[0, "low"] = 1.2
        df.loc[0, "open"] = 1.5
        TP.merge_index_daily_cache("sh000300", df, source="tencent",
                                   cache_dir=self.cache_dir)
        got = json.loads(self.fp.read_text(encoding="utf-8"))
        row = [r for r in got["rows"] if r["date"] == "2026-12-16"][0]
        self.assertEqual(row["amount"], 300)

    def test_concurrent_merges_do_not_lose_new_dates(self):
        from concurrent.futures import ThreadPoolExecutor
        from core.market_data import tencent_provider as TP
        dates = ["2026-12-17", "2026-12-18", "2026-12-19", "2026-12-21"]
        def worker(d):
            df = self._df([self._row(d, close=10.0 + int(d[-2:]) / 100.0)])
            return TP.merge_index_daily_cache("sh000300", df, source="gm",
                                              cache_dir=self.cache_dir)
        with ThreadPoolExecutor(max_workers=4) as ex:
            res = list(ex.map(worker, dates))
        self.assertTrue(all(x.get("status") == "ok" for x in res), res)
        got = json.loads(self.fp.read_text(encoding="utf-8"))
        got_dates = {r["date"] for r in got["rows"]}
        for d in dates:
            self.assertIn(d, got_dates)
        self.assertEqual(len(got["rows"]), 2 + len(dates))

    def test_alive_cache_lock_times_out_and_dead_lock_recovers(self):
        from core.market_data import tencent_provider as TP
        lock_fp = self.cache_dir / ".index_sh000300.cache.lock"
        lock_fp.write_text(json.dumps({"pid": os.getpid(), "token": "other"}),
                           encoding="utf-8")
        out = TP.merge_index_daily_cache("sh000300", self._df([self._row()]),
                                         cache_dir=self.cache_dir, lock_timeout=0.1)
        self.assertEqual(out["status"], "lock_timeout")
        lock_fp.write_text(json.dumps({"pid": 999999, "token": "dead"}),
                           encoding="utf-8")
        with mock.patch.object(TP, "_cache_pid_alive", return_value=False):
            out2 = TP.merge_index_daily_cache("sh000300", self._df([self._row()]),
                                              cache_dir=self.cache_dir, lock_timeout=2.0)
        self.assertEqual(out2["status"], "ok")
        self.assertFalse(lock_fp.exists())
        dates = [r["date"] for r in json.loads(self.fp.read_text(encoding="utf-8"))["rows"]]
        self.assertIn("2026-12-22", dates)

    def test_double_reclaimer_only_one_lock_holder(self):
        from core.market_data import tencent_provider as TP
        lock_fp = self.cache_dir / ".index_sh000300.cache.lock"
        lock_fp.write_text(json.dumps({"pid": 999999, "token": "dead"}),
                           encoding="utf-8")
        barrier = threading.Barrier(2)
        holders, errors = [], []

        def worker(i):
            barrier.wait()
            try:
                h = TP._index_cache_lock_handle(str(self.cache_dir), "sh000300",
                                                timeout=0.15)
                holders.append(h)
                time.sleep(0.3)
                TP._index_cache_lock_release(h)
            except TimeoutError as e:
                errors.append(str(e))

        with mock.patch.object(TP, "_cache_pid_alive", return_value=False):
            ths = [threading.Thread(target=worker, args=(i,)) for i in range(2)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=5)
        self.assertEqual(len(holders), 1)
        self.assertEqual(len(errors), 1)
        self.assertFalse(lock_fp.exists())

    def test_repeat_merge_no_duplicate_and_forming_not_verified(self):
        from core.market_data import tencent_provider as TP
        df = self._df([self._row("2026-12-22", close=8.0)])
        a = TP.merge_index_daily_cache("sh000300", df, source="gm",
                                       forming_dates=["2026-12-22"], cache_dir=self.cache_dir)
        b = TP.merge_index_daily_cache("sh000300", df, source="gm",
                                       forming_dates=["2026-12-22"], cache_dir=self.cache_dir)
        self.assertEqual(a["n_rows"], b["n_rows"])
        got = json.loads(self.fp.read_text(encoding="utf-8"))
        self.assertEqual([r["date"] for r in got["rows"]].count("2026-12-22"), 1)
        self.assertIn("2026-12-22", got["forming"])
        self.assertNotIn("2026-12-22", got["eod_verified"])


class TestForceRefreshIndexWriteback(unittest.TestCase):
    def test_valid_target_merges_into_shared_cache(self):
        from scripts import equity_daily as ED
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            fp = cache / "index_sh000300.json"
            fp.write_text(json.dumps({"rows": [
                {"date": "2026-12-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                 "volume": 100, "amount": 200}]}), encoding="utf-8")
            df = pd.DataFrame([
                {"date": "2026-12-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                 "volume": 100, "amount": 200},
                {"date": "2026-12-16", "open": 1.5, "high": 2.5, "low": 1.2, "close": 2.0,
                 "volume": 150, "amount": 300},
                {"date": "2026-12-22", "open": 4000, "high": 4010, "low": 3990, "close": 4005,
                 "volume": 1000, "amount": 5000},
            ])
            df.attrs["source"] = "eastmoney"
            with mock.patch.object(ED, "_KLINE_DIR", str(cache)), \
                    mock.patch("core.market_data.facade.MarketDataFacade.index_daily",
                               return_value=df):
                got, note = ED.force_refresh_index("sh000300", "2026-12-22")
            self.assertIs(got, df)
            self.assertIn("cache_rows=3", note)
            data = json.loads(fp.read_text(encoding="utf-8"))
            self.assertEqual(data["rows"][-1]["date"], "2026-12-22")
            self.assertEqual(data["rows"][-1]["amount"], 5000)
            self.assertEqual(data["eod_verified"], ["2026-12-22"])
            self.assertEqual(len(data["rows"]), 3)

    def test_fake_amount_target_not_written_or_verified(self):
        from scripts import equity_daily as ED
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            fp = cache / "index_sh000300.json"
            fp.write_text(json.dumps({"rows": [
                {"date": "2026-12-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                 "volume": 100, "amount": 200}]}), encoding="utf-8")
            df = pd.DataFrame([
                {"date": "2026-12-15", "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                 "volume": 100, "amount": 200},
                {"date": "2026-12-22", "open": 4000, "high": 4010, "low": 3990,
                 "close": 4005, "volume": 1000, "amount": 1000},
            ])
            df.attrs["source"] = "tencent"
            with mock.patch.object(ED, "_KLINE_DIR", str(cache)), \
                    mock.patch("core.market_data.facade.MarketDataFacade.index_daily",
                               return_value=df), \
                    mock.patch.object(ED, "_quote_patch_index", return_value=(None, None)):
                got, note = ED.force_refresh_index("sh000300", "2026-12-22")
            self.assertIn("benchmark_unavailable", note)
            data = json.loads(fp.read_text(encoding="utf-8"))
            self.assertEqual(len(data["rows"]), 1)
            self.assertNotIn("2026-12-22", data.get("eod_verified") or [])

    def test_placeholder_target_not_written(self):
        from scripts import equity_daily as ED
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            fp = cache / "index_sh000300.json"
            fp.write_text(json.dumps({"rows": []}), encoding="utf-8")
            df = pd.DataFrame([{"date": "2026-12-22", "open": 2198.2, "high": 2198.2,
                                "low": 2198.2, "close": 2198.2, "volume": 0, "amount": 0}])
            df.attrs["source"] = "gm"
            with mock.patch.object(ED, "_KLINE_DIR", str(cache)), \
                    mock.patch("core.market_data.facade.MarketDataFacade.index_daily",
                               return_value=df), \
                    mock.patch.object(ED, "_quote_patch_index", return_value=(None, None)):
                got, note = ED.force_refresh_index("sh000300", "2026-12-22")
            self.assertIn("benchmark_unavailable", note)
            self.assertEqual(json.loads(fp.read_text(encoding="utf-8"))["rows"], [])


class TestResolveAsOfVerifiedIndex(unittest.TestCase):
    def test_calendar_target_is_independent_of_eod_and_forming_markers(self):
        from t_io.validation.factor_mining import ic_monitor as IM
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            payload = {
                "rows": [{"date": "2026-12-21", "close": 1}, {"date": "2026-12-22", "close": 2}],
                "eod_verified": ["2026-12-22"], "forming": [],
            }
            (cache / "index_sh000300.json").write_text(json.dumps(payload), encoding="utf-8")
            got = IM.resolve_as_of("2026-12-22", cache)
            self.assertEqual(str(got["as_of"].date()), "2026-12-22")
            self.assertTrue(got["calendar_verified"])
            payload["forming"] = ["2026-12-22"]
            payload["eod_verified"] = []
            (cache / "index_sh000300.json").write_text(json.dumps(payload), encoding="utf-8")
            got2 = IM.resolve_as_of("2026-12-22", cache)
            # forming/eod_verified 是数据质量状态，不再篡改独立交易日历的目标日。
            # 目标日数据能否消费由 panel/Manifest 质量闸另行 fail-closed。
            self.assertEqual(str(got2["as_of"].date()), "2026-12-22")
            self.assertTrue(got2["calendar_verified"])

if __name__ == "__main__":
    unittest.main(verbosity=2)
