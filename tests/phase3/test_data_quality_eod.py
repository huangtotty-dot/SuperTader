# -*- coding: utf-8 -*-
"""每日盘后数据质量门禁：audit / data_quality 状态 / EOD 钩子 / 复盘段 / 巡检卡。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import daily_volume_repair as dvr  # noqa: E402
from core import data_quality as dq  # noqa: E402
from core import eod_tasks as et  # noqa: E402
from core import freshness_patrol as fp  # noqa: E402

DAY = "2026-12-30"


def _write_cache(root, code, rows):
    (Path(root) / f"{code}.json").write_text(
        json.dumps({"date": rows[-1]["date"], "rows": rows}, ensure_ascii=False),
        encoding="utf-8")


class TestAuditTodayRows(unittest.TestCase):
    def test_ok_and_bad_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cache"
            root.mkdir()
            _write_cache(root, "600000", [{"date": DAY, "close": 10.0, "volume": 1000.0,
                                           "amount": 1_000_000.0}])
            _write_cache(root, "688561", [{"date": DAY, "close": 39.54, "volume": 10000.0,
                                           "amount": 39_540_000.0}])
            _write_cache(root, "002212", [{"date": DAY, "close": 10.43, "volume": 55853.55,
                                           "amount": 6_108_316_828.0}])
            qb = Path(tmp) / "quote_bus.json"
            qb.write_text(json.dumps({
                "600000": {"q": {"ts_date": DAY, "vol_hand": 1000.0, "price": 10.0}},
                "688561": {"q": {"ts_date": DAY, "vol_hand": 1_000_000.0, "price": 39.54}},
            }), encoding="utf-8")
            out = dvr.audit_today_rows(DAY, cache_dir=root, quote_bus_path=qb)
            self.assertEqual(out["today_rows_n"], 3)
            self.assertEqual(out["unit_bad_n"], 1)
            self.assertEqual(out["unit_bad_samples"][0]["code"], "002212")
            self.assertEqual(out["quote_mismatch_n"], 0)


class TestDataQualityState(unittest.TestCase):
    def test_run_daily_quality_writes_state_and_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cache"
            root.mkdir()
            _write_cache(root, "600000", [{"date": DAY, "close": 10.0, "volume": 1000.0,
                                           "amount": 1_000_000.0}])
            st = Path(tmp) / "state"
            st.mkdir()
            quote = Path(tmp) / "quote_bus.json"
            quote.write_text("{}", encoding="utf-8")
            with mock.patch.object(dvr, "repair_all", return_value={
                    "changed_files": 0, "changed_rows": 0, "write_err": 0, "by_reason": {},
                    "eod_restored": 0}), \
                    mock.patch.object(dvr, "active_missing_from_cache", return_value=[]):
                q = dq.run_daily_quality(DAY, mode="prescan", repair=True,
                                         cache_dir=root, quote_bus_path=quote,
                                         state_dir=st, scan_state_dir=st)
            self.assertEqual(q["status"], "ok")
            saved = json.loads((st / f"data_quality_{DAY}.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["prescan"]["status"], "ok")
            q2 = dq.run_daily_quality(DAY, mode="prescan", repair=False,
                                      cache_dir=root, quote_bus_path=quote,
                                      state_dir=st, scan_state_dir=st)
            self.assertIn(q2["status"], ("ok", "warn"))


class TestScanGateExcludesStrategyState(unittest.TestCase):
    def test_sibling_strategy_publication_does_not_break_gate(self):
        from core import scan_stability_gate as sg
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = root / "t_io" / "cache" / "daily_kline"
            d.mkdir(parents=True)
            (d / "600000.json").write_text(json.dumps({"rows": [{"date": DAY}]}), encoding="utf-8")
            sr = root / "t_io" / "state" / "sector_rotation_ma5"
            sr.mkdir(parents=True)
            (sr / "scan_latest.json").write_text('{"v":1}', encoding="utf-8")
            g0 = sg.begin_scan_gate(DAY, root=root)
            self.assertTrue(g0.get("ok"), g0)
            # 兄弟策略发布改写了其自身状态文件：不应触发 inputs_changed
            (sr / "scan_latest.json").write_text('{"v":2}', encoding="utf-8")
            (sr / "pending.json").write_text('{"buy":[]}', encoding="utf-8")
            g1 = sg.end_scan_gate(DAY, g0, root=root)
            self.assertTrue(g1.get("ok"), g1)
            # 真实数据输入（日线缓存）改变仍必须 fail-closed
            g2 = sg.begin_scan_gate(DAY, root=root)
            (d / "600000.json").write_text(json.dumps({"rows": [{"date": DAY, "x": 1}]}),
                                           encoding="utf-8")
            g3 = sg.end_scan_gate(DAY, g2, root=root)
            self.assertFalse(g3.get("ok"))
            self.assertEqual(g3.get("reason"), "inputs_changed_during_scan")


class TestScanDataQualityGate(unittest.TestCase):
    def test_missing_cache_dir_skips_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = dq.scan_data_quality_gate(DAY, root=tmp)
        self.assertTrue(out["ok"])
        self.assertEqual(out.get("skipped"), "no_cache_dir")

    def test_clean_gate_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "t_io" / "cache" / "daily_kline"
            cache.mkdir(parents=True)
            _write_cache(cache, "600000", [{"date": DAY, "close": 10.0, "volume": 1000.0,
                                            "amount": 1_000_000.0}])
            qb = root / "t_io" / "state" / "quote_bus.json"
            qb.parent.mkdir(parents=True)
            qb.write_text(json.dumps({"600000": {"q": {
                "ts_date": DAY, "vol_hand": 1000.0, "price": 10.0}}}), encoding="utf-8")
            with mock.patch.object(dvr, "repair_all", return_value={
                    "files": 1, "changed_files": 0, "changed_rows": 0,
                    "by_reason": {}, "write_err": 0, "samples": [], "recent_rows": 12}), \
                    mock.patch.object(dvr, "active_missing_from_cache", return_value=[]):
                out = dq.scan_data_quality_gate(DAY, root=root)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["reason"], "ok")
            self.assertEqual(out["audit"]["today_rows_n"], 1)

    def test_dry_diff_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / "t_io" / "cache" / "daily_kline"
            cache.mkdir(parents=True)
            _write_cache(cache, "600000", [{"date": DAY, "close": 10.0, "volume": 1000.0,
                                            "amount": 1_000_000.0}])
            with mock.patch.object(dvr, "repair_all", return_value={
                    "files": 1, "changed_files": 1, "changed_rows": 2,
                    "by_reason": {"tdx": 2}, "write_err": 0,
                    "samples": [{"code": "600000", "date": DAY,
                                 "old": 1.0, "new": 100.0, "why": "tdx"}],
                    "recent_rows": 12}):
                out = dq.scan_data_quality_gate(DAY, root=root)
            self.assertFalse(out["ok"])
            self.assertEqual(out["reason"], "volume_unit_diff")
            self.assertEqual(out["issues"][0]["n"], 2)


class TestEodWiring(unittest.TestCase):
    def test_today_bar_repair_ok_respects_data_quality_fail(self):
        self.assertFalse(et._today_bar_repair_ok(
            {"fetch_err": 0, "data_quality": {"status": "fail"}}))
        self.assertTrue(et._today_bar_repair_ok(
            {"fetch_err": 0, "data_quality": {"status": "ok"}}))

    def test_run_today_bar_repair_attaches_quality(self):
        with mock.patch("core.daily_repair.fix_today_rows",
                        return_value={"total": 0, "fetch_err": 0}), \
                mock.patch("core.data_quality.run_daily_quality",
                           return_value={"status": "ok", "mode": "prescan"}) as runq:
            rep = et._run_today_bar_repair(datetime(2026, 12, 30, 15, 12, 0))
        self.assertEqual(rep["data_quality"]["status"], "ok")
        self.assertEqual(runq.call_args.kwargs["mode"], "prescan")

    def test_post_tdx_quality_uses_post_mode(self):
        with mock.patch("core.data_quality.run_daily_quality",
                        return_value={"status": "ok"}) as runq:
            et._run_post_tdx_data_quality(datetime(2026, 12, 30, 15, 40, 0))
        self.assertEqual(runq.call_args.kwargs["mode"], "post_tdx")
        self.assertEqual(runq.call_args.kwargs["recent_rows"], dq.EOD_POST_TDX_ROWS)


class TestFreshnessCard(unittest.TestCase):
    def test_card_shows_data_quality_line(self):
        rep = {"ts": "2026-12-30 15:45:00", "date": DAY,
               "artifacts": [{"name": "daily_kline", "stale": 0, "total": 400,
                              "worst_gap": 0, "examples": []}],
               "newly_stale": [],
               "data_quality": {"status": "ok", "mode": "post_tdx", "today_rows_n": 5000,
                                "unit_bad_n": 0, "quote_mismatch_n": 0,
                                "active_missing_n": 0, "issue_codes": []}}
        card = fp.format_card(rep)
        text = card["content"]["text"]
        self.assertIn("数据质量 ✅ok", text)
        self.assertIn("量额异常 0", text)


class TestDailyReviewSection(unittest.TestCase):
    def test_daily_review_consumes_quality_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "t_io" / "validation" / "daily_review" / "daily_review.py"
            script.parent.mkdir(parents=True)
            shutil.copy2(_ROOT / "t_io/validation/daily_review/daily_review.py", script)
            (root / "t_io" / "state").mkdir(parents=True)
            (root / "t_io" / "logs").mkdir(parents=True)
            (root / "t_io" / "logs" / "closure_audit.jsonl").write_text("", encoding="utf-8")
            (root / "t_io" / "logs" / f"t_trader_sys_{DAY}.log").write_text("", encoding="utf-8")
            (root / "doc" / "每日复盘").mkdir(parents=True)
            md = root / "doc" / "每日复盘" / f"{DAY}_复盘.md"
            md.write_text("# 复盘\n", encoding="utf-8")
            (root / "t_io" / "state" / f"holdings_daily_{DAY}.json").write_text(
                json.dumps({"date": DAY, "eod": True, "holdings": []}, ensure_ascii=False),
                encoding="utf-8")
            qstate = {
                "date": DAY, "updated_at": f"{DAY} 15:18:00",
                "prescan": {"date": DAY, "mode": "prescan", "status": "ok",
                            "checked_at": f"{DAY} 15:16:00",
                            "today_audit": {"today_rows_n": 5000, "unit_bad_n": 0,
                                            "quote_mismatch_n": 0, "amount_missing_n": 0},
                            "volume_repair": {"changed_files": 0, "changed_rows": 0,
                                              "by_reason": {}, "eod_restored": 0},
                            "coverage": {"active_missing_n": 0, "active_missing_sample": []},
                            "scans": {"main_wave": {"as_of": DAY, "diagnostics": {
                                "universe_n": 5000, "pool_n": 600, "signal_n": 1}}},
                            "issues": []},
            }
            (root / "t_io" / "state" / f"data_quality_{DAY}.json").write_text(
                json.dumps(qstate, ensure_ascii=False), encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run([sys.executable, str(script), "--date", DAY],
                                  cwd=str(root), env=env, text=True, encoding="utf-8",
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            res = json.loads((root / "t_io/validation/daily_review" /
                              f"daily_review_{DAY}.json").read_text(encoding="utf-8"))
            self.assertEqual(res["data_quality"]["status"], "ok")
            self.assertEqual(res["data_quality"]["today_rows_n"], 5000)
            report = md.read_text(encoding="utf-8")
            self.assertIn("盘后数据质量", report)
            self.assertIn("主升浪扫描", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
