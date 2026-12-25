# -*- coding: utf-8 -*-
"""OSC 高候选日基本面过滤前向影子（纯离线合成测试）。"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_fundamental_shadow as S  # noqa: E402


class TestOscFundamentalShadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "t_io" / "cache" / "daily_kline").mkdir(parents=True)
        (self.root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json").write_text(
            json.dumps({"rows": [{"date": d} for d in
                                 ("2026-12-22", "2026-12-23", "2026-12-24", "2026-12-25")]}),
            encoding="utf-8")
        (self.root / "t_io" / "state" / "weak_strong_book").mkdir(parents=True)
        (self.root / "t_io" / "cache" / "fundamental" / "eastmoney_yjbb").mkdir(parents=True)
        self._write_fin()

    def tearDown(self):
        self._tmp.cleanup()

    def _write_fin(self):
        # Q2: 全部 -2% 净利同比；Q3: 分化 + 一只公告日晚于 12-23（不应被 PIT 使用）
        q2_rows, q3_rows = [], []
        profiles = {
            "000001": (12.0, 35.0, "2026-12-20"),
            "000002": (99.0, 50.0, "2026-12-24"),
            "000003": (8.0, 20.0, "2026-12-23"),
            "000004": (-1.0, 60.0, "2026-12-23"),
            "000005": (4.0, 31.0, "2026-12-23"),
            "000006": (3.0, 35.0, "2026-12-23"),
            "000007": (2.0, 40.0, "2026-12-23"),
            "000008": (1.0, 10.0, "2026-12-23"),
        }
        for code, (py, gm, notice) in profiles.items():
            q2_rows.append({
                "SECURITY_CODE": code, "SECURITY_NAME_ABBR": code,
                "REPORTDATE": "2026-06-30 00:00:00", "NOTICE_DATE": "2026-08-15 00:00:00",
                "BASIC_EPS": 0.5, "WEIGHTAVG_ROE": 6.0, "BPS": 5.0,
                "MGJYXJJE": 0.2, "XSMLL": 30.0, "YSTZ": 5.0, "SJLTZ": -2.0,
            })
            q3_rows.append({
                "SECURITY_CODE": code, "SECURITY_NAME_ABBR": code,
                "REPORTDATE": "2026-09-30 00:00:00", "NOTICE_DATE": f"{notice} 00:00:00",
                "BASIC_EPS": 0.8, "WEIGHTAVG_ROE": 9.0, "BPS": 5.2,
                "MGJYXJJE": 0.3, "XSMLL": gm, "YSTZ": 8.0, "SJLTZ": py,
            })
        fin = self.root / "t_io" / "cache" / "fundamental" / "eastmoney_yjbb"
        (fin / "raw_20260630.json").write_text(
            json.dumps({"period": "20260630", "rows": q2_rows}), encoding="utf-8")
        (fin / "raw_20260930.json").write_text(
            json.dumps({"period": "20260930", "rows": q3_rows}), encoding="utf-8")

    def _write_day(self, day, n=8, picks_n=4):
        gaps = [0.08, 0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01]
        codes = [f"00000{i}" for i in range(1, 9)][:n]
        stocks = [{"code": c, "name": f"股票{c}", "board": "测试", "gap": gaps[i],
                   "open_gap": gaps[i] / 2, "status": "picked" if i < picks_n else "spare",
                   "rank": i + 1 if i < picks_n else None, "reason": "ok"}
                  for i, c in enumerate(codes)]
        picks = [dict(x) for x in stocks[:picks_n]]
        dec = {"date": day, "generated_at": f"{day} 10:00:05",
               "strategy": "oversold_gap_confirm",
               "funnel": {"n_tradable": len(stocks), "pool_n": len(stocks)},
               "stocks": stocks, "picks": picks}
        cands = {c: {"prev_close": 10.0, "ma20": 11.0, "board": "测试", "name": f"股票{c}"}
                 for c in codes}
        pre = {"date": day, "generated_at": f"{day} 09:24:00",
               "universe": "full_market", "ok": True,
               "candidates_n": len(cands), "candidates": cands}
        state = self.root / "t_io" / "state" / "weak_strong_book"
        (state / f"decision_{day}.json").write_text(json.dumps(dec, ensure_ascii=False), encoding="utf-8")
        (state / f"prescreen_{day}.json").write_text(json.dumps(pre, ensure_ascii=False), encoding="utf-8")

    def _bars(self, code, d0, d1, hit_target=False):
        entry = 10.0
        d0b = {"10:00": {"open": 9.9, "close": entry, "high": 10.1, "low": 9.8,
                         "volume": 1000, "amount": 10000}}
        d1b = {}
        for c in S.D1_CLOCKS:
            d1b[c] = {"open": 10.0, "close": 10.15, "high": 10.2, "low": 9.9,
                      "volume": 1000, "amount": 10000}
        if hit_target and code == "000001":
            d1b["09:35"]["high"] = 10.5
            d1b["09:45"]["high"] = 10.5
        d1b["10:00"]["close"] = 10.2
        return {d0: d0b, d1: d1b}

    def test_before_start_refused_and_no_files(self):
        self._write_day("2026-12-22")
        rec, info = S.build_record("2026-12-22", root=self.root)
        self.assertEqual(rec["status"], "not_started")
        self.assertFalse(info["written"])
        self.assertFalse((self.root / S.OUT_REL / "records" / "2026-12-22.json").exists())

    def test_low_signal_falls_back_to_baseline(self):
        self._write_day("2026-12-23", n=2, picks_n=2)
        rec, _ = S.build_record("2026-12-23", root=self.root)
        self.assertEqual(rec["status"], "ok")
        self.assertFalse(rec["high_signal"])
        self.assertEqual(rec["signal_n"], 2)
        base_codes = [p["code"] for p in rec["arms"]["baseline"]["picks"]]
        self.assertEqual(base_codes, ["000001", "000002"])
        for a in ("profit", "profit_margin"):
            self.assertFalse(rec["arms"][a]["applied"])
            self.assertEqual([p["code"] for p in rec["arms"][a]["picks"]], base_codes)

    def test_high_signal_applies_pit_profit_and_margin_filters(self):
        self._write_day("2026-12-23", n=8)
        rec, info = S.build_record("2026-12-23", root=self.root)
        self.assertEqual(rec["status"], "ok")
        self.assertTrue(rec["high_signal"])
        self.assertEqual(rec["signal_n"], 8)
        self.assertTrue(info["written"])
        self.assertTrue(rec["baseline_matches_decision_picks"])
        base = [p["code"] for p in rec["arms"]["baseline"]["picks"]]
        self.assertEqual(base, ["000001", "000002", "000003", "000004"])
        # profit_yoy>0，PIT：000002 的 Q3 在 12-24 才公告，12-23 只能用 Q2(-2) => 被过滤
        profit = [p["code"] for p in rec["arms"]["profit"]["picks"]]
        self.assertEqual(profit, ["000001", "000003", "000005", "000006"])
        pm = [p["code"] for p in rec["arms"]["profit_margin"]["picks"]]
        self.assertEqual(pm, ["000001", "000005", "000006", "000007"])
        self.assertEqual(rec["arms"]["baseline"]["picks"][0]["entry_price_ref"], 10.8)
        self.assertTrue(all(rec["arms"]["profit"]["applied"] for _ in [0]))
        self.assertTrue(rec["arms"]["profit_margin"]["applied"])
        # 幂等：同输入不重写、不改变 recorded_at
        rec2, info2 = S.build_record("2026-12-23", root=self.root)
        self.assertFalse(info2["written"])
        self.assertTrue(info2.get("idempotent"))
        self.assertEqual(rec2["recorded_at"], rec["recorded_at"])
        self.assertFalse((self.root / "t_io" / "state" / "weak_strong_book" / "fills_2026-12-23.json").exists())

    def test_late_decision_never_rewrites_missing_natural_record(self):
        first, first_info = S.build_record("2026-12-23", root=self.root)
        self.assertEqual(first["status"], "missing_decision")
        self.assertTrue(first_info["written"])
        fp = self.root / S.OUT_REL / "records" / "2026-12-23.json"
        before = fp.read_bytes()
        self._write_day("2026-12-23", n=8)
        second, second_info = S.build_record("2026-12-23", root=self.root)
        self.assertEqual(second["status"], "missing_decision")
        self.assertFalse(second_info["written"])
        self.assertTrue(second_info["natural_sample_frozen"])
        self.assertTrue(second_info["late_input_observed"])
        self.assertNotEqual(second_info["existing_input_hash"],
                            second_info["observed_input_hash"])
        self.assertEqual(fp.read_bytes(), before)
        public = S.record_day("2026-12-23", root=self.root)
        self.assertTrue(public["natural_sample_frozen"])
        self.assertTrue(public["late_input_observed"])

    def test_settle_returns_target_and_summary(self):
        self._write_day("2026-12-23", n=8)
        S.build_record("2026-12-23", root=self.root)
        calls = []

        def fake_fetch(code, d0, d1):
            calls.append((code, d0, d1))
            return self._bars(code, d0, d1, hit_target=(code == "000001"))

        res = S.settle_record("2026-12-23", "2026-12-24", root=self.root, fetch_fn=fake_fetch)
        self.assertEqual(res["status"], "settled")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-23.json").read_text(encoding="utf-8"))
        self.assertEqual(mark["status"], "settled")
        # 000001 早盘最高 10.5 >= 10.3 => 目标价成交
        base_picks = {p["code"]: p for p in mark["arms"]["baseline"]["picks"]}
        self.assertTrue(base_picks["000001"]["target_hit"])
        self.assertEqual(base_picks["000001"]["exit_reason"], "target_3pct")
        self.assertAlmostEqual(base_picks["000001"]["exit_px"], 10.3)
        self.assertFalse(base_picks["000002"]["target_hit"])
        self.assertEqual(base_picks["000002"]["exit_reason"], "d1_1000")
        # 目标限价高于 10:00 卖收益
        self.assertGreater(base_picks["000001"]["ret_m_target_3"],
                           base_picks["000001"]["ret_d1_1000"])
        # 每日 4 槽：sum / 4
        exp_base = sum(p["ret_d1_1000"] for p in mark["arms"]["baseline"]["picks"]) / 4.0
        self.assertAlmostEqual(mark["arms"]["baseline"]["daily"]["d1_1000"], exp_base)
        self.assertNotEqual([p["code"] for p in mark["arms"]["profit"]["picks"]],
                            [p["code"] for p in mark["arms"]["baseline"]["picks"]])
        # 幂等：重复结算不重复请求/不改 settled_at
        n_calls = len(calls)
        res2 = S.settle_record("2026-12-23", "2026-12-24", root=self.root, fetch_fn=fake_fetch)
        self.assertEqual(res2["status"], "settled")
        self.assertEqual(len(calls), n_calls)
        summ = S.build_summary(root=self.root)
        self.assertEqual(summ["sample"]["n_recorded"], 1)
        self.assertEqual(summ["sample"]["n_settled"], 1)
        self.assertEqual(summ["sample"]["n_high_signal_settled"], 1)
        self.assertEqual(summ["sample"]["n_filter_applied_settled"], 1)
        self.assertEqual(summ["arms"]["profit"]["measures"]["d1_1000"]["delta_vs_baseline"]["n_days"], 1)
        self.assertEqual(summ["arms"]["profit_margin"]["n_changed_days"], 1)
        self.assertFalse(summ["sample"]["production_change_authorized"])

    def test_missing_bars_stay_pending_then_retry(self):
        self._write_day("2026-12-23", n=8)
        S.build_record("2026-12-23", root=self.root)

        def bad_fetch(code, d0, d1):
            if code == "000002":
                return {}
            return self._bars(code, d0, d1)

        res = S.settle_record("2026-12-23", "2026-12-24", root=self.root, fetch_fn=bad_fetch)
        self.assertEqual(res["status"], "pending_bars")
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-23.json").read_text(encoding="utf-8"))
        self.assertEqual(mark["missing_codes"], ["000002"])
        summ = S.build_summary(root=self.root)
        self.assertEqual(summ["sample"]["n_settled"], 0)
        self.assertEqual(summ["sample"]["n_pending_days"], 1)
        # 重试补齐后 settled
        res2 = S.settle_record("2026-12-23", "2026-12-25", root=self.root,
                               fetch_fn=lambda c, a, b: self._bars(c, a, b))
        self.assertEqual(res2["status"], "settled")
        summ2 = S.build_summary(root=self.root)
        self.assertEqual(summ2["sample"]["n_settled"], 1)

    def _kline_payload(self, bars):
        rows = []
        for day in sorted(bars):
            for clock in sorted(bars[day]):
                b = bars[day][clock]
                rows.append(",".join(str(v) for v in (
                    f"{day} {clock}:00", b["open"], b["close"], b["high"], b["low"],
                    b["volume"], b["amount"], 0, 0, 0, 0)))
        return {"data": {"klines": rows}}

    def test_real_parser_accepts_complete_response_and_settles(self):
        self._write_day("2026-12-23", n=2, picks_n=2)
        S.build_record("2026-12-23", root=self.root)
        payloads = [self._kline_payload(self._bars(c, "2026-12-23", "2026-12-24"))
                    for c in ("000001", "000002")]
        with mock.patch("core.market_data.http_pool.pooled_get",
                        side_effect=[json.dumps(p) for p in payloads]) as get:
            res = S.settle_record("2026-12-23", "2026-12-24", root=self.root)
        self.assertEqual(res["status"], "settled")
        self.assertEqual(get.call_count, 2)
        mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-23.json")
                          .read_text(encoding="utf-8"))
        self.assertEqual(mark["bars_sources"], {"000001": "eastmoney_5min",
                                                "000002": "eastmoney_5min"})

    def test_response_failures_have_distinct_categories(self):
        valid_bars = self._bars("600328", "2026-12-23", "2026-12-24")
        invalid_row = "2026-12-24 09:35:00,x,10,10,9,100,1000,0,0,0,0"
        cases = [
            ("network", None, OSError("offline"), "network_error"),
            ("empty_response", "", None, "response_empty"),
            ("invalid_json", "not-json", None, "invalid_json"),
            ("empty_data", {"data": None}, None, "empty_data"),
            ("empty_klines", {"data": {"klines": []}}, None, "empty_klines"),
            ("structure", {"data": {"klines": {"changed": True}}}, None,
             "response_structure_error"),
            ("invalid_ohlc", {"data": {"klines": [invalid_row]}}, None, "all_rows_invalid"),
        ]
        for label, payload, error, expected in cases:
            with self.subTest(label=label):
                text = json.dumps(payload) if payload is not None else None
                if label == "empty_response":
                    text = ""
                elif label == "invalid_json":
                    text = "not-json"
                with mock.patch("core.market_data.http_pool.pooled_get",
                                return_value=text, side_effect=error):
                    bars, diag = S.fetch_eastmoney_5min_diagnosed(
                        "600328", "2026-12-23", "2026-12-24")
                self.assertEqual(bars, {})
                self.assertEqual(diag["category"], expected)
        missing = self._bars("600328", "2026-12-23", "2026-12-24")
        del missing["2026-12-24"]["09:45"]
        with mock.patch("core.market_data.http_pool.pooled_get",
                        return_value=json.dumps(self._kline_payload(missing))):
            _, diag = S.fetch_eastmoney_5min_diagnosed("600328", "2026-12-23", "2026-12-24")
        self.assertEqual(diag["category"], "missing_required_bars")
        self.assertEqual(diag["missing_required"]["2026-12-24"], ["09:45"])
        # 完整解析路径单独对拍，避免失败用例掩盖正常路径。
        with mock.patch("core.market_data.http_pool.pooled_get",
                        return_value=json.dumps(self._kline_payload(valid_bars))):
            bars, diag = S.fetch_eastmoney_5min_diagnosed("600328", "2026-12-23", "2026-12-24")
        self.assertEqual(diag["category"], "ok")
        self.assertEqual(bars, valid_bars)

    def test_cache_complete_corrupt_mismatch_and_invalid_are_audited(self):
        fp = S._bars_path(self.root, "2026-12-23", "600328")
        good = self._bars("600328", "2026-12-23", "2026-12-24")
        S._atomic_write(fp, {"code": "600328", "d0": "2026-12-23",
                             "d1": "2026-12-24", "bars": good})
        diagnostics = []
        bars, src = S._get_bars(self.root, "600328", "2026-12-23", "2026-12-24",
                                fetch_fn=lambda *a: self.fail("完整缓存不应请求网络"),
                                diagnostics=diagnostics)
        self.assertEqual(bars, good)
        self.assertEqual(src, "cache")
        self.assertEqual(diagnostics[0]["cache"]["status"], "complete")

        fp.write_text("{broken", encoding="utf-8")
        diagnostics = []
        bars, _ = S._get_bars(self.root, "600328", "2026-12-23", "2026-12-24",
                              fetch_fn=lambda *a: {}, diagnostics=diagnostics)
        self.assertEqual(bars, {})
        self.assertEqual(diagnostics[0]["cache"]["status"], "unreadable")
        self.assertEqual(diagnostics[0]["category"], "empty_fetch_result")

        S._atomic_write(fp, {"code": "600328", "d0": "2026-12-23",
                             "d1": "2026-12-22", "bars": good})
        diagnostics = []
        _, src = S._get_bars(self.root, "600328", "2026-12-23", "2026-12-24",
                             fetch_fn=lambda *a: good, diagnostics=diagnostics)
        self.assertEqual(src, "eastmoney_5min")
        self.assertEqual(diagnostics[0]["cache"]["status"], "range_mismatch")

        bad = json.loads(json.dumps(good))
        bad["2026-12-24"]["09:35"]["open"] = -1
        S._atomic_write(fp, {"code": "600328", "d0": "2026-12-23",
                             "d1": "2026-12-24", "bars": bad})
        diagnostics = []
        bars, _ = S._get_bars(self.root, "600328", "2026-12-23", "2026-12-24",
                              fetch_fn=lambda *a: {}, diagnostics=diagnostics)
        self.assertEqual(bars, {})
        self.assertEqual(diagnostics[0]["cache"]["status"], "invalid_bars")
        self.assertEqual(diagnostics[0]["cache"]["invalid_bar_fields"]
                         ["2026-12-24 09:35"], ["open"])

    def test_repeated_pending_attempts_keep_history_and_never_partial_settle(self):
        self._write_day("2026-12-23", n=8)
        S.build_record("2026-12-23", root=self.root)

        def one_missing(code, d0, d1):
            return {} if code == "000002" else self._bars(code, d0, d1)

        for expected_attempt in (1, 2):
            result = S.settle_record("2026-12-23", "2026-12-24", root=self.root,
                                     fetch_fn=one_missing)
            self.assertEqual(result["status"], "pending_bars")
            mark = json.loads((self.root / S.OUT_REL / "marks" / "2026-12-23.json")
                              .read_text(encoding="utf-8"))
            self.assertEqual(mark["attempts"], expected_attempt)
            self.assertEqual(len(mark["attempt_history"]), expected_attempt)
            self.assertEqual(mark["missing_codes"], ["000002"])
            self.assertEqual(mark["missing_clocks"]["000002"]["2026-12-24"],
                             list(S.D1_CLOCKS))
            self.assertEqual(mark["last_error_categories"]["000002"], "empty_fetch_result")
            self.assertEqual(mark["arms"], {})
            summary = S.build_summary(self.root)
            self.assertEqual(summary["sample"]["n_settled"], 0)
            self.assertEqual(summary["pending"][0]["last_error_category"],
                             "empty_fetch_result")

    def test_missing_decision_and_not_settled_remain_distinct(self):
        self._write_day("2026-12-25", n=1, picks_n=1)
        result = S.record_and_settle("2026-12-25", root=self.root)
        self.assertEqual(result["status"], "ok")
        missing = S.record_day("2026-12-24", root=self.root)
        self.assertEqual(missing["status"], "missing_decision")
        summary = S.build_summary(self.root)
        issue = next(x for x in summary["issues"] if x["date"] == "2026-12-24")
        pending = next(x for x in summary["pending"] if x["date"] == "2026-12-25")
        self.assertEqual(issue["status"], "missing_decision")
        self.assertEqual(pending["mark_status"], "not_settled")
        self.assertEqual(summary["sample"]["n_settled"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
