# -*- coding: utf-8 -*-
"""2026-W51 工程修复计划 A–H 专项测试（全离线、临时夹具）。"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT), str(ROOT / "execution" / "auto")):
    if p not in sys.path:
        sys.path.insert(0, p)

from core import manual_kpi as MK  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402
from core import chart_cache as CC  # noqa: E402
from oversold_gap_confirm import account_coverage as COV  # noqa: E402
from oversold_gap_confirm import executor, fillbackfill, hooks  # noqa: E402
import scripts.equity_daily as ED  # noqa: E402


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RECOVER = _load(ROOT / "scripts" / "experiment" /
                "w51_recover_002963_20261218.py", "w51_recover_mod")
DEV20 = _load(ROOT / "scripts" / "experiment" /
              "w51_dev20_repair_20261218.py", "w51_dev20_mod")
EQREP = _load(ROOT / "scripts" / "experiment" /
              "w51_equity_repair_20261218.py", "w51_eqrep_mod")

# W51 受控 apply 前冻结备份：生产账本/EOD 已被后续交易日滚动更新，测试不得依赖已 apply 的实时状态。
W51_VALIDATION = ROOT / "t_io/validation/w51_engineering_repair_20261218"
FROZEN_PRE_A_POSITIONS = (
    W51_VALIDATION / "kimi_controlled_apply/A_apply/apply_backups/"
    "2026-12-18_222355/positions.json.bak")
FROZEN_PRE_B_EQUITY_DIR = (
    W51_VALIDATION / "kimi_controlled_apply/B_apply/apply_backups/"
    "20261218_222755_171593")


def _copy_frozen_pre_a_book(dst_parent):
    """复制 apply 前 7 只持仓的冻结账本，并附上 12-17 历史委托/成交证据。"""
    book_dir = Path(dst_parent) / "book"
    book_dir.mkdir()
    shutil.copy2(FROZEN_PRE_A_POSITIONS, book_dir / "positions.json")
    for fn in ("fills_2026-12-17.json", "order_intents_2026-12-17.json"):
        shutil.copy2(ROOT / "t_io/state/weak_strong_book" / fn, book_dir / fn)
    return book_dir


def _build_frozen_pre_b_root(dst_parent):
    """构造 12-17/18 修复前冻结根：metrics 来自 apply 备份，其余为历史只读证据。"""
    root = Path(dst_parent) / "frozen_root"
    metrics = root / "t_io/metrics"
    metrics.mkdir(parents=True)
    for date in ("2026-12-17", "2026-12-18"):
        shutil.copy2(FROZEN_PRE_B_EQUITY_DIR / f"equity_daily_{date}.json.bak",
                     metrics / f"equity_daily_{date}.json")
    # 12-11/12-16 不属于本次修复范围，作为连续性前置证据原样复制。
    for date in ("2026-12-11", "2026-12-16"):
        shutil.copy2(ROOT / f"t_io/metrics/equity_daily_{date}.json",
                     metrics / f"equity_daily_{date}.json")
    bridge = root / "t_io/bridge"
    bridge.mkdir(parents=True)
    for date in ("2026-12-17", "2026-12-18"):
        shutil.copy2(ROOT / f"t_io/bridge/heartbeat_{date}.jsonl",
                     bridge / f"heartbeat_{date}.jsonl")
    for date in ("2026-12-17", "2026-12-18"):
        events = ROOT / f"t_io/bridge/events_{date.replace('-', '')}.jsonl"
        if events.exists():
            shutil.copy2(events, bridge / events.name)
    book = root / "t_io/state/weak_strong_book"
    book.mkdir(parents=True)
    fills = ROOT / "t_io/state/weak_strong_book/fills_2026-12-18.json"
    if fills.exists():
        shutil.copy2(fills, book / fills.name)
    kline_dir = root / "t_io/cache/daily_kline"
    kline_dir.mkdir(parents=True)
    index_fp = ROOT / "t_io/cache/daily_kline/index_sh000001.json"
    shutil.copy2(index_fp, kline_dir / index_fp.name)
    codes = set()
    for date in ("2026-12-17", "2026-12-18"):
        for line in (ROOT / f"t_io/bridge/heartbeat_{date}.jsonl").read_text(
                encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                hb = json.loads(line)
            except Exception:
                continue
            for gs in (hb.get("positions") or {}):
                codes.add(str(gs).split(".")[-1].split("_")[0])
    for code in sorted(codes):
        src = ROOT / f"t_io/cache/daily_kline/{code}.json"
        if src.exists():
            shutil.copy2(src, kline_dir / src.name)
    return root


class TestA_AccountCoverageAndRecovery(unittest.TestCase):
    def test_002963_account_only_attributed_and_buy_blocked_sell_continues(self):
        acct = {
            "SZSE.300220": {"qty": 600}, "SZSE.300097": {"qty": 10800},
            "SZSE.301276": {"qty": 300}, "SZSE.002963": {"qty": 300},
            "SHSE.603776": {"qty": 100}, "SHSE.603839": {"qty": 100},
            "SZSE.300310": {"qty": 500},
        }
        book = {"open": {
            "300220": {"qty": 600}, "300097": {"qty": 10800},
            "301276": {"qty": 300}, "603776": {"qty": 100},
            "603839": {"qty": 100}, "300310": {"qty": 500},
        }}
        ev = [{"code": "002963", "side": "BUY", "filled_qty": 300,
               "status": "expired", "filled_price": 15.489999771118164,
               "order_id": "oid-002963", "date": "2026-12-17"}]
        res = COV.evaluate_account_book_coverage(
            acct, book, evidence=ev, exemptions={},
            snapshot_at="2026-12-18T14:55:59",
            latest_order_terminal_at="2026-12-18 14:50:08",
            today="2026-12-18")
        self.assertEqual(res["account_only"], ["002963"])
        self.assertEqual(res["account_only_detail"]["002963"]["qty"], 300)
        self.assertEqual(res["unclassified_account_positions"], [])
        self.assertEqual(res["book_only"], [])
        self.assertEqual(res["quantity_mismatch"], {})
        self.assertFalse(res["buy_side_allowed"])
        self.assertEqual(res["coverage_status"], "incomplete")
        self.assertEqual(res["covered_sell_codes"],
                         ["300097", "300220", "300310", "301276", "603776", "603839"])
        self.assertTrue(any(a["kind"] == "account_only_osc_attributed"
                            and a["severity"] == "P0" for a in res["alerts"]))
        self.assertEqual(hooks.sell_codes(
            type("RT", (), {"book_dir": str(ROOT / "t_io/state/weak_strong_book")})(),
            coverage=res), res["covered_sell_codes"])

    def test_book_only_quantity_mismatch_exempt_vs_unknown(self):
        acct = {"000001": {"qty": 100}, "000002": {"qty": 300},
                "000003": {"qty": 200}, "000004": {"qty": 500}}
        book = {"open": {"000001": {"qty": 100}, "000002": {"qty": 200},
                         "000003": {"qty": 200}, "ORPHAN1": {"qty": 10},
                         "LEGACY1": {"qty": 10}}}
        acct["LEGACY1"] = {"qty": 10}
        ev = [{"code": "000001", "side": "BUY", "filled_qty": 100}]
        res = COV.evaluate_account_book_coverage(
            acct, book, evidence=ev,
            exemptions={"LEGACY1": "owner:legacy_holdout"},
            snapshot_at="2026-12-18 14:00:00", today="2026-12-18")
        self.assertEqual(res["quantity_mismatch"]["000002"],
                         {"book_qty": 200, "account_qty": 300, "diff": -100})
        self.assertEqual(res["book_only"], ["ORPHAN1"])
        self.assertEqual(res["unclassified_account_positions"], ["000004"])
        self.assertEqual(res["exempted_codes"], ["LEGACY1"])
        self.assertIn("000002", res["covered_sell_codes"])
        self.assertNotIn("ORPHAN1", res["covered_sell_codes"])
        self.assertNotIn("LEGACY1", res["covered_sell_codes"])
        self.assertNotIn("000004", res["covered_sell_codes"])
        self.assertFalse(res["buy_side_allowed"])
        # explicit exemption removes the legacy position from gap keys
        res2 = COV.evaluate_account_book_coverage(
            {"000001": {"qty": 100}, "LEGACY1": {"qty": 10}},
            {"open": {"000001": {"qty": 100}}},
            evidence=ev, exemptions={"LEGACY1": "owner:explicit"},
            snapshot_at="2026-12-18 14:00:00", today="2026-12-18")
        self.assertEqual(res2["exempted_codes"], ["LEGACY1"])
        self.assertEqual(res2["unclassified_account_positions"], [])
        self.assertTrue(res2["buy_side_allowed"])
        self.assertEqual(res2["coverage_status"], "complete")

    def test_missing_or_pre_terminal_snapshot_unverified_fail_closed(self):
        book = {"open": {"000001": {"qty": 100}}}
        acct = {"000001": {"qty": 100}}
        r1 = COV.evaluate_account_book_coverage(
            acct, book, evidence=[], snapshot_at=None, today="2026-12-18")
        self.assertFalse(r1["buy_side_allowed"])
        self.assertEqual(r1["coverage_status"], "unverified_snapshot")
        self.assertEqual(r1["covered_sell_codes"], ["000001"])
        r2 = COV.evaluate_account_book_coverage(
            acct, book, evidence=[], snapshot_at="2026-12-18T14:57:01",
            latest_order_terminal_at="2026-12-18 15:00:00", today="2026-12-18")
        self.assertFalse(r2["buy_side_allowed"])
        self.assertIn("account_snapshot_before_latest_order_terminal",
                      r2["snapshot_issues"])

    def test_002963_partial_expired_terminal_does_not_delete_real_shares(self):
        with tempfile.TemporaryDirectory() as td:
            book = {"updated_at": "", "open": {
                "002963": {"entry_date": "2026-12-17", "entry_price": 15.49,
                           "qty": 300, "board": "地产", "days_held": 1}},
                    "closed": {}}
            Path(td, "positions.json").write_text(json.dumps(book), encoding="utf-8")
            rec = {"code": "002963", "symbol": "SZSE.002963", "side": "BUY",
                   "price": 15.49, "qty_placed": 2400, "filled_qty": 300,
                   "filled_price": 15.489999771118164, "status": "partial",
                   "booked_qty": 2400, "order_id": "oid-002963"}
            fills = {"date": "2026-12-17", "buys": [rec], "summary": {}}
            Path(td, "fills_2026-12-17.json").write_text(
                json.dumps(fills), encoding="utf-8")
            res = fillbackfill.apply_reject(td, {
                "time": "2026-12-17 15:00:00", "code": "002963",
                "side": "BUY", "qty": 2400, "status": 12,
                "order_id": "oid-002963"}, log=lambda *a: None)
            self.assertIn("preserved_partial", res["action"])
            b = json.loads(Path(td, "positions.json").read_text(encoding="utf-8"))
            self.assertEqual(b["open"]["002963"]["qty"], 300)

    def test_recovery_dry_run_apply_idempotent_and_rollback(self):
        # 使用 apply 前的冻结账本，避免读取生产已恢复/已换仓状态
        with tempfile.TemporaryDirectory() as td:
            book_dir = _copy_frozen_pre_a_book(td)
            hb_file = ROOT / "t_io/bridge/heartbeat_2026-12-18.jsonl"
            plan = RECOVER.build_proposal(ROOT, book_dir, hb_file, "2026-12-18")
            self.assertEqual(plan["status"], "PROPOSED_RECOVERY")
            pr = plan["proposed_record"]
            self.assertEqual(pr["qty"], 300)
            self.assertEqual(pr["entry_date"], "2026-12-17")
            self.assertEqual(pr["entry_price"], 15.49)
            self.assertEqual(pr["buy_fee"], 5.0)
            self.assertEqual(pr["prev_close"], 15.16)
            self.assertAlmostEqual(pr["ma20"], 15.335, places=9)
            self.assertAlmostEqual(pr["dev20"], round(15.16 / 15.335 - 1.0, 6), places=9)
            self.assertEqual(pr["days_held"], 1)
            self.assertFalse(plan["history_fill_event_created"])
            self.assertFalse(plan["history_sell_order_created"])
            # account no longer holds -> no recovery
            snap = Path(td) / "hb.jsonl"
            snap.write_text(json.dumps({"positions": {}, "cash": 1.0,
                                        "account_snapshot_at": "2026-12-18T14:55:59"}) + "\n",
                            encoding="utf-8")
            p2 = RECOVER.build_proposal(ROOT, book_dir, snap, "2026-12-18")
            self.assertEqual(p2["status"], "NO_RECOVERY_ACCOUNT_NOT_HOLDING")
            # missing snapshot
            p3 = RECOVER.build_proposal(ROOT, book_dir,
                                        Path(td) / "missing.jsonl", "2026-12-18")
            self.assertEqual(p3["status"], "BLOCKED_ACCOUNT_SNAPSHOT")
            # apply / idempotent / rollback on temp frozen book
            p4 = RECOVER.build_proposal(ROOT, book_dir, hb_file, "2026-12-18")
            before_sha = hashlib.sha256((book_dir / "positions.json").read_bytes()).hexdigest()
            fills_sha_before = hashlib.sha256((book_dir / "fills_2026-12-17.json").read_bytes()).hexdigest()
            out = Path(td) / "out"
            r1 = RECOVER.apply_plan(p4, str(ROOT / "t_io/bridge/heartbeat_2026-12-18.jsonl"),
                                    str(out), str(book_dir), "2026-12-18")
            self.assertEqual(r1["status"], "APPLIED")
            self.assertTrue(Path(r1["backup_path"]).exists())
            b = json.loads((book_dir / "positions.json").read_text(encoding="utf-8"))
            self.assertEqual(b["open"]["002963"]["qty"], 300)
            self.assertEqual(hashlib.sha256((book_dir / "fills_2026-12-17.json").read_bytes()).hexdigest(),
                             fills_sha_before)
            r2 = RECOVER.apply_plan(p4, str(ROOT / "t_io/bridge/heartbeat_2026-12-18.jsonl"),
                                    str(out), str(book_dir), "2026-12-18")
            self.assertIn(r2["status"], ("ALREADY_PRESENT_NOOP", "REFUSED_NOT_PROPOSED"))
            self.assertFalse(r2["formal_ledger_modified"])
            rb = RECOVER.rollback(r1["backup_path"], str(book_dir))
            self.assertEqual(rb["status"], "ROLLED_BACK")
            self.assertEqual(hashlib.sha256((book_dir / "positions.json").read_bytes()).hexdigest(),
                             before_sha)
            self.assertEqual(hashlib.sha256((book_dir / "fills_2026-12-17.json").read_bytes()).hexdigest(),
                             fills_sha_before)


class TestB_EquityContinuityAndRepair(unittest.TestCase):
    def test_prev_chain_never_skips_invalid_adjacent_day(self):
        with tempfile.TemporaryDirectory() as td:
            old_metrics = ED._METRICS_DIR
            ED._METRICS_DIR = td
            try:
                Path(td, "equity_daily_2026-12-16.json").write_text(json.dumps({
                    "date": "2026-12-16", "data_status": "complete", "equity": 100.0,
                    "source": "仿真账户口径 | ok", "cash_snapshot_status": "ok"}), encoding="utf-8")
                # 12-17 invalid (stale cash snapshot), while 12-16 valid
                Path(td, "equity_daily_2026-12-17.json").write_text(json.dumps({
                    "date": "2026-12-17", "data_status": "complete", "equity": 200.0,
                    "source": "仿真账户口径 | stale", "cash_snapshot_status": "stale_pre_terminal"}),
                    encoding="utf-8")
                with mock.patch.object(ED, "_prev_trading_date", return_value="2026-12-17"):
                    info = ED.find_prev_equity_with_status("2026-12-18")
                    self.assertFalse(info["prev_chain_verified"])
                    self.assertIsNone(info["prev_equity"])
                    self.assertEqual(info["prev_equity_status"], "prev_cash_snapshot_stale")
                    self.assertEqual(ED.find_prev_equity("2026-12-18"), (None, None))
            finally:
                ED._METRICS_DIR = old_metrics

    def test_invalid_prev_keeps_equity_but_return_alpha_null(self):
        with tempfile.TemporaryDirectory() as td:
            metrics = Path(td) / "metrics"
            metrics.mkdir()
            Path(metrics, "equity_daily_2026-12-17.json").write_text(json.dumps({
                "date": "2026-12-17", "data_status": "complete", "equity": 100.0,
                "source": "仿真账户口径 | stale", "cash_snapshot_status": "stale_pre_terminal"}),
                encoding="utf-8")
            hb = {"cash": 5000.0, "positions": {}, "_ts": 1.0,
                  "account_snapshot_at": "2026-12-18T15:00:00"}
            with mock.patch.multiple(
                    ED, _METRICS_DIR=str(metrics),
                    force_refresh_index=mock.DEFAULT, index_ret=mock.DEFAULT,
                    heartbeat_tail=mock.DEFAULT, _apply_fill_overlay=mock.DEFAULT,
                    _eod_close=mock.DEFAULT, probe_addon=mock.DEFAULT,
                    t0_realized=mock.DEFAULT, _prev_trading_date=mock.DEFAULT) as m:
                m["force_refresh_index"].side_effect = lambda i, d: (i, "test")
                m["index_ret"].return_value = (0.01, "ok")
                m["heartbeat_tail"].return_value = hb
                m["_apply_fill_overlay"].return_value = ([], None)
                m["probe_addon"].return_value = (0.0, [], [])
                m["t0_realized"].return_value = (None, 0)
                m["_prev_trading_date"].return_value = "2026-12-17"
                out = ED.compute("2026-12-18")
            self.assertEqual(out["equity"], 5000.0)
            self.assertIsNone(out["account_ret"])
            self.assertIsNone(out["alpha"])
            self.assertEqual(out["data_status"], "prev_chain_unverified")
            self.assertEqual(out["prev_equity_status"], "prev_cash_snapshot_stale")
            self.assertEqual(out["return_status"], "prev_chain_unverified")
            self.assertEqual(out["previous_trading_date"], "2026-12-17")

    def test_equity_repair_closed_loop_prev_chain_and_12_18_recompute(self):
        """B 闭环：冻结备份上 apply → 修正记录作为 12-18 prev 重读 → 重算 12-18。"""
        with tempfile.TemporaryDirectory() as td:
            root = _build_frozen_pre_b_root(td)
            old_dirs = (ED._METRICS_DIR, ED._KLINE_DIR, ED._BRIDGE_DIR)
            ED._METRICS_DIR = str(root / "t_io/metrics")
            ED._KLINE_DIR = str(root / "t_io/cache/daily_kline")
            ED._BRIDGE_DIR = str(root / "t_io/bridge")
            try:
                plan = EQREP.build_plan(root, ("2026-12-17", "2026-12-18"))
                self.assertEqual(plan["status"], "PROPOSED_EQUITY_REPAIR")
                rec17_plan = plan["corrected_records"]["2026-12-17"]
                self.assertEqual(rec17_plan["cash_snapshot_status"], "ok")
                self.assertEqual(rec17_plan["cash_snapshot_pending_terminals"], [])
                self.assertNotIn("cash=412.60", rec17_plan["source"])
                rep = rec17_plan["repair"]
                self.assertEqual(rep["method"], "repaired_from_next_open_snapshot")
                self.assertEqual(rep["approval_status"], "PENDING_KIMI_APPROVAL_NOT_APPLIED")
                self.assertTrue(rep["evidence"].get("heartbeat_sha256"))
                self.assertTrue(rep["original_file_sha256"])
                self.assertIn("cash=412.60", rep["original_source"])
                self.assertTrue(rep.get("repaired_date"))
                official = json.loads(
                    (root / "t_io/metrics/equity_daily_2026-12-18.json")
                    .read_text(encoding="utf-8"))
                # 未修复的 stale 12-17 仍被连续性闸拒绝
                before = ED.find_prev_equity_with_status("2026-12-18")
                self.assertFalse(before["prev_chain_verified"])
                self.assertEqual(before["prev_equity_status"], "prev_cash_snapshot_stale")
                # 临时目录应用修正（不碰正式 metrics）
                r = EQREP.apply_plan(plan, root, root / "out",
                                     approval_ref="W51-B-CLOSED-LOOP-TEST-APPROVAL",
                                     operator="test_operator",
                                     applied_at="2026-12-18 22:00:00")
                self.assertEqual(r["status"], "APPLIED")
                info = ED.find_prev_equity_with_status("2026-12-18")
                self.assertTrue(info["prev_chain_verified"])
                self.assertEqual(info["prev_equity_status"], "ok")
                self.assertAlmostEqual(info["prev_equity"], 330565.40764816233, places=6)
                self.assertEqual(info["prev_date"], "2026-12-17")
                # 重算 12-18：冻结根内真实 heartbeat/EOD 取数，仅屏蔽指数联网刷新
                br, bar = official.get("benchmark_ret"), official.get("benchmark_aux_ret")
                with mock.patch.object(ED, "force_refresh_index",
                                       side_effect=lambda i, d: (None, "mocked")), \
                        mock.patch.object(ED, "index_ret",
                                          side_effect=[(br, "mocked"), (bar, "mocked")]):
                    out = ED.compute("2026-12-18")
                self.assertTrue(out["prev_chain_verified"])
                self.assertEqual(out["prev_equity_status"], "ok")
                self.assertAlmostEqual(out["prev_equity"], 330565.40764816233, places=6)
                self.assertAlmostEqual(out["equity"], 328301.1582932845, places=6)
                self.assertAlmostEqual(out["account_ret"], -0.00684962583044324, places=9)
                self.assertAlmostEqual(out["alpha"], -0.006388766327470208, places=9)
                self.assertEqual(out["data_status"], "complete")
                self.assertEqual(out["return_status"], "computed")
                self.assertEqual(out["cash_snapshot_status"], "ok")
                self.assertEqual(out["position_snapshot_status"], "ok")
            finally:
                ED._METRICS_DIR, ED._KLINE_DIR, ED._BRIDGE_DIR = old_dirs

    def test_equity_repair_final_apply_state_idempotency_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            root = _build_frozen_pre_b_root(td)
            old_dirs = (ED._METRICS_DIR, ED._KLINE_DIR, ED._BRIDGE_DIR)
            ED._METRICS_DIR = str(root / "t_io/metrics")
            ED._KLINE_DIR = str(root / "t_io/cache/daily_kline")
            ED._BRIDGE_DIR = str(root / "t_io/bridge")
            try:
                plan = EQREP.build_plan(root, ("2026-12-17", "2026-12-18"))
                self.assertEqual(plan["status"], "PROPOSED_EQUITY_REPAIR")
                chk = plan["checks"]
                self.assertAlmostEqual(chk["corrected_equity_12_17"], 330565.40764816233, places=6)
                self.assertAlmostEqual(chk["corrected_cash_12_17"], 32944.407648162334, places=6)
                self.assertAlmostEqual(chk["equity_12_18_unchanged"], 328301.1582932845, places=6)
                self.assertAlmostEqual(chk["corrected_account_ret_12_18"], -0.00684962583044324, places=9)
                self.assertNotAlmostEqual(chk["corrected_account_ret_12_18"], 0.1015575345, places=3)
                self.assertEqual(plan["untouched"][0]["date"], "2026-12-11")
                # dry-run 计划本身仍保留待批准状态与干跑文案（不得被 apply 反向污染）
                for d in ("2026-12-17", "2026-12-18"):
                    self.assertEqual(plan["corrected_records"][d]["repair"]["approval_status"],
                                     "PENDING_KIMI_APPROVAL_NOT_APPLIED")
                self.assertIn("pending Kimi approval (dry-run only)",
                              plan["corrected_records"]["2026-12-18"]["source"])
                official18_src = json.loads(
                    (root / "t_io/metrics/equity_daily_2026-12-18.json")
                    .read_text(encoding="utf-8"))["source"]
                out = root / "out"
                # 正式 apply 缺少真实 approval_ref / 占位引用必须拒绝且零写入
                for bad_ref in (None, "", "PENDING_KIMI_APPROVAL_NOT_APPLIED", "dry-run only"):
                    refused = EQREP.apply_plan(plan, root, out, approval_ref=bad_ref)
                    self.assertEqual(refused["status"], "REFUSED_APPROVAL_REF_MISSING")
                    self.assertFalse(refused["formal_metrics_modified"])
                for d in ("2026-12-17", "2026-12-18"):
                    self.assertEqual(
                        hashlib.sha256((root / f"t_io/metrics/equity_daily_{d}.json").read_bytes()).hexdigest(),
                        plan["input_hashes"][d]["sha256"])
                approval_ref = "W51-B-CONTROLLED-APPROVAL-TEST-001"
                operator = "test_operator"
                applied_at = "2026-12-18 22:00:00"
                r1 = EQREP.apply_plan(plan, root, out, approval_ref=approval_ref,
                                      operator=operator, applied_at=applied_at)
                self.assertEqual(r1["status"], "APPLIED")
                self.assertEqual(r1["approval_ref"], approval_ref)
                self.assertEqual(r1["operator"], operator)
                self.assertEqual(r1["applied_at"], applied_at)
                self.assertEqual(r1["approval_status"], EQREP.FINAL_APPROVAL_STATUS)
                self.assertTrue(r1["formal_metrics_modified"])
                after_first = {}
                for d in ("2026-12-17", "2026-12-18"):
                    fp = root / f"t_io/metrics/equity_daily_{d}.json"
                    after_first[d] = fp.read_bytes()
                    rec = json.loads(after_first[d].decode("utf-8"))
                    rep = rec["repair"]
                    self.assertEqual(rep["approval_status"], EQREP.FINAL_APPROVAL_STATUS)
                    self.assertEqual(rep["approval_ref"], approval_ref)
                    self.assertEqual(rep["applied_by"], operator)
                    self.assertEqual(rep["applied_at"], applied_at)
                    self.assertTrue(rep["original_source"])
                    self.assertIn("original_source", rec["source"])
                    low_src = str(rec["source"]).lower()
                    for bad in ("pending kimi", "dry-run", "dry run", "待批准", "未 apply", "not_applied"):
                        self.assertNotIn(bad, low_src, f"{d} final source contains {bad}")
                rec17 = json.loads(after_first["2026-12-17"].decode("utf-8"))
                rec18 = json.loads(after_first["2026-12-18"].decode("utf-8"))
                self.assertAlmostEqual(rec17["equity"], 330565.40764816233, places=6)
                self.assertAlmostEqual(rec18["account_ret"], -0.00684962583044324, places=9)
                self.assertIn("cash=412.60", rec17["repair"]["original_source"])
                self.assertNotIn("cash=412.60", rec17["source"])
                self.assertEqual(rec18["repair"]["original_source"], official18_src)
                # apply 不污染内存中的 dry-run plan
                self.assertEqual(plan["corrected_records"]["2026-12-17"]["repair"]["approval_status"],
                                 "PENDING_KIMI_APPROVAL_NOT_APPLIED")
                # 第二次 apply：审计字段不同也必须按稳定修复身份/最终目标状态识别 NOOP，零改写
                r2 = EQREP.apply_plan(plan, root, out,
                                      approval_ref="W51-B-RETRY-APPROVAL-REF-002",
                                      operator="other_operator",
                                      applied_at="2026-12-18 22:05:00")
                self.assertEqual(r2["status"], "ALREADY_APPLIED_NOOP")
                self.assertFalse(r2["formal_metrics_modified"])
                self.assertEqual(len(r2["applied"]), 2)
                self.assertTrue(all(a.get("status") == "ALREADY_APPLIED_NOOP" for a in r2["applied"]))
                self.assertTrue(all(a.get("backup_path") is None for a in r2["applied"]))
                for d in ("2026-12-17", "2026-12-18"):
                    self.assertEqual(
                        (root / f"t_io/metrics/equity_daily_{d}.json").read_bytes(),
                        after_first[d], f"{d} NOOP 不得改写文件")
                self.assertEqual(len(list((out / "apply_backups").iterdir())), 1)
                # 无审批参数的重入也仅做已最终状态 NOOP，不产生写入
                r3 = EQREP.apply_plan(plan, root, out)
                self.assertEqual(r3["status"], "ALREADY_APPLIED_NOOP")
                self.assertFalse(r3["formal_metrics_modified"])
                # rollback 从首轮备份恢复两份原始文件哈希
                backup_dir = Path(r1["applied"][0]["backup_path"]).parent
                rb = EQREP.rollback(backup_dir, root)
                self.assertEqual(rb["status"], "ROLLED_BACK")
                for d in ("2026-12-17", "2026-12-18"):
                    self.assertEqual(
                        hashlib.sha256((root / f"t_io/metrics/equity_daily_{d}.json").read_bytes()).hexdigest(),
                        plan["input_hashes"][d]["sha256"])
            finally:
                ED._METRICS_DIR, ED._KLINE_DIR, ED._BRIDGE_DIR = old_dirs

class TestC_PricePrecision(unittest.TestCase):
    def test_300310_noise_not_breach_real_over_limit_still_breach(self):
        self.assertFalse(executor.price_exceeds_limit(4.570000171661377, 4.57))
        self.assertFalse(executor.price_exceeds_limit(4.57, 4.57))
        self.assertFalse(executor.price_exceeds_limit(4.56, 4.57))
        self.assertTrue(executor.price_exceeds_limit(4.5701, 4.57))
        self.assertTrue(executor.price_exceeds_limit(10.01, 10.0))
        self.assertFalse(executor.price_exceeds_limit(float("nan"), 4.57))
        self.assertFalse(executor.price_exceeds_limit(float("inf"), 4.57))
        self.assertFalse(executor.price_exceeds_limit(-1, 4.57))
        rec = {"code": "300310", "qty_placed": 500, "filled_qty": 500,
               "filled_price": 4.570000171661377, "execution_limit_price": 4.57,
               "status": "filled_by_event"}
        executor._settle_buy_budget_record(rec)
        self.assertNotIn("budget_bound_breach", rec)
        issues = executor._budget_bound_issues({"buys": [rec]})
        self.assertEqual(issues, [])
        rec_bad = dict(rec, filled_price=4.5701, code="300310")
        issues2 = executor._budget_bound_issues({"buys": [rec_bad]})
        self.assertEqual(issues2[0]["kind"], "fill_above_execution_limit")
        rec_nan = dict(rec, filled_price=float("nan"))
        self.assertIsNone(executor._positive_price(rec_nan["filled_price"]))
        rec_missing = {"code": "600001", "qty_placed": 100, "filled_qty": 0,
                       "filled_price": None, "status": "submitted",
                       "qty_remaining": 100}
        issues3 = executor._budget_bound_issues({"buys": [rec_missing]})
        self.assertTrue(any(i["kind"] == "missing_execution_limit" for i in issues3))


class TestD_Dev20EntryFields(unittest.TestCase):
    def test_register_fillbackfill_cross_day_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td, "positions.json")
            p.write_text(json.dumps({"updated_at": "", "open": {}, "closed": {}}), encoding="utf-8")
            r1 = {"code": "600001", "status": "filled", "filled_qty": 100,
                  "filled_price": 10.0, "gap": 0.05, "dev20": -0.02}
            picks = [{"code": "600001", "board": "测试"}]
            b = executor.register_buys_to_book(td, "2026-12-17", [r1], picks,
                                               {"600001": 10.2}, {"600001": 10.4})
            rec = b["open"]["600001"]
            self.assertAlmostEqual(rec["dev20"], round(10.2 / 10.4 - 1.0, 6), places=9)
            self.assertEqual(rec["prev_close"], 10.2)
            self.assertAlmostEqual(rec["ma20"], 10.4, places=9)
            # cross-day add: old batch dev20 preserved, new batch separately recorded
            r2 = {"code": "600001", "status": "filled", "filled_qty": 100,
                  "filled_price": 11.0, "gap": 0.07, "dev20": 0.08}
            b2 = executor.register_buys_to_book(td, "2026-12-18", [r2], picks,
                                                {"600001": 11.5}, {"600001": 10.5})
            rec2 = b2["open"]["600001"]
            self.assertEqual(rec2["qty"], 200)
            self.assertAlmostEqual(rec2["dev20"], rec["dev20"], places=9)
            self.assertEqual(len(rec2["batch_additions"]), 1)
            self.assertEqual(rec2["batch_additions"][0]["entry_date"], "2026-12-18")
            self.assertAlmostEqual(rec2["batch_additions"][0]["prev_close"], 11.5, places=9)
            # fillbackfill new entry inherits fields from fill record
            fills = {"date": "2026-12-18", "picks": [{"code": "600002", "gap": 0.03}]}
            Path(td, "fills_2026-12-18.json").write_text(json.dumps(fills), encoding="utf-8")
            rec_fill = {"code": "600002", "order_id": "oid2", "side": "BUY",
                        "qty_placed": 100, "filled_qty": 0, "status": "submitted",
                        "price": 5.0, "prev_close": 5.2, "ma20": 5.5,
                        "dev20": round(5.2 / 5.5 - 1.0, 6)}
            fills["buys"] = [rec_fill]
            Path(td, "fills_2026-12-18.json").write_text(json.dumps(fills), encoding="utf-8")
            fillbackfill.apply_fill(td, {"time": "2026-12-18 10:00:01", "code": "600002",
                                         "side": "BUY", "qty": 100, "price": 5.01,
                                         "order_id": "oid2"}, log=lambda *a: None)
            b3 = executor.load_book(td)
            self.assertAlmostEqual(b3["open"]["600002"]["dev20"],
                                   round(5.2 / 5.5 - 1.0, 6), places=9)
            # missing original input -> null + explicit risk_field_missing
            rec_old = {"code": "600003", "order_id": "oid3", "side": "BUY",
                       "qty_placed": 100, "filled_qty": 0, "status": "submitted",
                       "price": 6.0}
            fills["buys"] = [rec_old]
            Path(td, "fills_2026-12-18.json").write_text(json.dumps(fills), encoding="utf-8")
            fillbackfill.apply_fill(td, {"time": "2026-12-18 10:00:02", "code": "600003",
                                         "side": "BUY", "qty": 100, "price": 6.01,
                                         "order_id": "oid3"}, log=lambda *a: None)
            b4 = executor.load_book(td)
            self.assertIsNone(b4["open"]["600003"]["dev20"])
            self.assertEqual(b4["open"]["600003"].get("risk_field_missing"), "dev20")

    def test_dev20_dryrun_actual_4_plus_002963_and_300220_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            book_dir = _copy_frozen_pre_a_book(td)
            plan = DEV20.build_plan(
                ROOT, "2026-12-18", book_dir,
                W51_VALIDATION / "A_002963_recovery_dry_run/recovery_plan.json")
            by = {r["code"]: r for r in plan["records"]}
            for code, expected in (("300097", round(7.3 / 7.6855 - 1, 6)),
                                   ("301276", round(14.09 / 14.4345 - 1, 6)),
                                   ("603839", round(5.32 / 5.402 - 1, 6)),
                                   ("603776", round(16.81 / 16.9925 - 1, 6)),
                                   ("002963", -0.011412)):
                self.assertEqual(by[code]["status"],
                                 "PROPOSED_DEV20_RECOVERY" if code != "002963"
                                 else "MISSING_FROM_BOOK_PENDING_A_RECOVERY")
                self.assertAlmostEqual(by[code]["proposed"]["dev20"], expected, places=6)
                self.assertEqual(by[code]["risk_field_missing"], [])
            self.assertEqual(by["300220"]["status"], "SKIPPED_OWNER_EXEMPT_UNCHANGED")
            self.assertEqual(by["300220"]["before"]["dev20"], 0.021521)


class TestE_SavedAtParsing(unittest.TestCase):
    def test_whitelist_suffix_parse_and_reject_garbage(self):
        dt, tag = C.parse_saved_at("2026-12-18 15:13:23 eod_verified")
        self.assertEqual(dt.strftime("%Y-%m-%d %H:%M:%S"), "2026-12-18 15:13:23")
        self.assertEqual(tag, "eod_verified")
        dt, tag = C.parse_saved_at("2026-12-18 15:12:30 today_bar_repair")
        self.assertEqual(tag, "today_bar_repair")
        dt, tag = C.parse_saved_at("2026-12-18 15:12:30 today_bar_repair eod_verified")
        self.assertEqual(tag, "today_bar_repair+eod_verified")
        self.assertIsNotNone(dt)
        self.assertIsNone(C._dt("2026-12-18 15:12:30 garbage_suffix"))
        self.assertIsNone(C._dt("2026-12-18 15:12:30 eod_verified extra_junk"))
        self.assertIsNone(C._dt("not-a-time eod_verified"))
        # timezone normalized safely
        dt, tag = C.parse_saved_at("2026-12-18T15:12:30+08:00 eod_verified")
        self.assertIsNotNone(dt)
        self.assertIsNone(dt.tzinfo)
        self.assertEqual(tag, "eod_verified")

    def test_12_18_four_eod_caches_complete_after_fix(self):
        expected = {"000541": 4.66, "002012": 5.59, "300310": 4.44, "301318": 23.25}
        diag = json.loads((W51_VALIDATION / "diagnostics/eod_cache_audit.json")
                          .read_text(encoding="utf-8"))
        self.assertTrue(diag["all_complete"])
        frozen_rows = {r["code"]: r for r in diag["rows"]}
        for code, close in expected.items():
            # 生产日缓存已被后续交易日重写(saved_at/eod_verified 变为 12-23)；
            # 用冻结审计记录中的 12-18 元数据 + 当前缓存中仍保留的真实历史行还原夹具。
            live = json.loads((ROOT / f"t_io/cache/daily_kline/{code}.json")
                              .read_text(encoding="utf-8-sig"))
            rows = [r for r in (live.get("rows") or [])
                    if str(r.get("date") or "") <= "2026-12-18"]
            frozen = frozen_rows[code]
            self.assertEqual(frozen["status"], "complete")
            payload = {
                "date": "2026-12-18",
                "saved_at": frozen["saved_at_raw"],
                "forming": [],
                "rows": rows,
                "eod_verified": ["2026-12-18"],
            }
            aud = C.audit_eod_cache(payload, "2026-12-18", "2026-12-18 23:59:59")
            self.assertEqual(aud["status"], "complete", (code, aud))
            self.assertEqual(aud["close"], close)
            self.assertNotIn("daily_saved_at_missing_or_before_1500", aud["reasons"])
            self.assertEqual(aud["saved_at_parsed"], frozen["saved_at_parsed"])
            self.assertEqual(aud["saved_at_source_tag"], frozen["saved_at_source_tag"])
        rerun = json.loads((W51_VALIDATION / "E_gap_pit1_rerun/summary.json")
                           .read_text(encoding="utf-8"))
        self.assertEqual(rerun["sample"]["open_censored_trades"], 4)
        self.assertEqual(rerun["sample"]["closed_round_trips_constructed"], 0)
        self.assertEqual(rerun["sample"]["not_run_trades"], 0)


class TestF_PrefetchAndRegime(unittest.TestCase):
    def test_lock_only_reclaims_proven_dead_owner(self):
        with tempfile.TemporaryDirectory() as td:
            old_state, old_lock = CC._STATE_DIR, CC._LOCK_FP
            CC._STATE_DIR = Path(td)
            CC._LOCK_FP = Path(td) / "chart_prefetch.lock"
            try:
                # live lock (current pid) never reclaimed even if mtime old
                CC._LOCK_FP.write_text(f"{os.getpid()} {__import__('time').time()}",
                                       encoding="utf-8")
                os.utime(CC._LOCK_FP, (1, 1))
                self.assertFalse(CC._acquire_lock(ttl=1))
                self.assertTrue(CC._LOCK_FP.exists())
                # unreadable lock conservatively alive
                CC._LOCK_FP.write_text("garbage", encoding="utf-8")
                self.assertFalse(CC._acquire_lock(ttl=1))
                self.assertTrue(CC._LOCK_FP.exists())
                # proven dead pid reclaimed
                import psutil
                dead = None
                for pid in range(400000, 400200):
                    if not psutil.pid_exists(pid):
                        dead = pid
                        break
                self.assertIsNotNone(dead)
                CC._LOCK_FP.write_text(f"{dead} {__import__('time').time()}", encoding="utf-8")
                self.assertTrue(CC._acquire_lock(ttl=99999))
                CC._release_lock()
            finally:
                CC._STATE_DIR, CC._LOCK_FP = old_state, old_lock

    def test_prefetch_skip_classification_and_failure_reasons(self):
        with tempfile.TemporaryDirectory() as td:
            old_dir = CC._DAILY_CACHE_DIR
            CC._DAILY_CACHE_DIR = Path(td)
            try:
                now = __import__("datetime").datetime(2026, 12, 18, 15, 27)
                # verified current
                Path(td, "000001.json").write_text(json.dumps({
                    "date": "2026-12-18",
                    "rows": [{"date": "2026-12-18", "close": 10}],
                    "eod_verified": ["2026-12-18"]}), encoding="utf-8")
                # unverified current date -> must not skip
                Path(td, "000002.json").write_text(json.dumps({
                    "date": "2026-12-18",
                    "rows": [{"date": "2026-12-18", "close": 10}],
                    "eod_verified": []}), encoding="utf-8")
                self.assertEqual(CC._current_skip_reason("000001", now=now),
                                 "skipped_current_eod_verified")
                self.assertIsNone(CC._current_skip_reason("000002", now=now))
                rep = CC.classify_prefetch_current(["000001", "000002"], now=now)
                self.assertEqual(rep["skipped"], 1)
                self.assertEqual(rep["skip_reason_counts"],
                                 {"skipped_current_eod_verified": 1})
                # provider exception records per-code failed reason, no fake success
                class Prov:
                    def daily_many(self, chunk, days=250):
                        raise ConnectionError("terminal_down")
                with mock.patch("core.market_data.get_provider", return_value=Prov()):
                    stat = CC.prefetch_daily(["000002"], now=now, retries=0, sleep_s=0)
                self.assertEqual(stat["got"], 0)
                self.assertEqual(stat["failed"], 1)
                self.assertEqual(stat["failed_codes"][0]["code"], "000002")
                self.assertIn("provider_exception", stat["failed_codes"][0]["reason"])
                self.assertTrue(stat["provider_errors"])
            finally:
                CC._DAILY_CACHE_DIR = old_dir
        diag = json.loads((ROOT / "t_io/validation/w51_engineering_repair_20261218/"
                           "diagnostics/prefetch_12_18_diagnostic.json").read_text(encoding="utf-8"))
        self.assertEqual(diag["requested"], 5410)
        self.assertEqual(diag["skipped"], 5395)
        self.assertEqual(diag["skip_reason_counts"]["skipped_current_eod_verified"], 5387)
        self.assertEqual(diag["skip_reason_counts"]["skipped_current_prefetch_fresh"], 8)
        self.assertEqual(diag["failed_count"], 15)
        self.assertTrue(diag["external_data_blocked"])

    def test_eod_regime_replay_non_na_and_stale_rejected(self):
        rerun = json.loads((ROOT / "t_io/validation/w51_engineering_repair_20261218/"
                            "F_eod_regime_rerun/book_dir/decision_regime_2026-12-18.jsonl")
                           .read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(rerun["phase"], "eod")
        self.assertEqual(rerun["regime"], "range")
        self.assertEqual(rerun["as_of"], "2026-12-18")
        self.assertEqual(rerun["input_version"][:7], "sha256:")
        self.assertNotIn("TypeError", str(rerun["degraded"]))
        from scripts import osc_decision_regime as OR
        self.assertIn("stale_input", OR._context_with_input_guard(
            {"requested_date": "2026-12-18", "effective_date": "2026-12-17",
             "input_last_date": "2026-12-17", "input_version": "sha256:x"},
            "2026-12-18")["degraded"])


class TestG_ManualKPIAndH_Diagnostics(unittest.TestCase):
    def test_manual_kpi_actual_inputs_and_na_semantics(self):
        res = MK.compute_manual_kpi("2026-12-18", ROOT / "t_io/state", root=ROOT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["snapshot"]["current_status"], "ok")
        self.assertEqual(res["snapshot"]["previous_status"], "ok")
        self.assertEqual(res["snapshot"]["source_schema"], "holdings_daily_v1")
        self.assertEqual(res["snapshot"]["holdings_count"], 7)
        self.assertEqual(res["K2_cost_change"]["status"], "ok")
        self.assertEqual(res["K3_base_drift"]["status"], "ok")
        self.assertEqual(res["K3_base_drift"]["drift_total"], 0)
        self.assertNotEqual(res["K3_base_drift"]["drift_total"], -125200)
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            r_missing = MK.compute_manual_kpi("2026-12-18", state, root=None)
            self.assertEqual(r_missing["status"], "input_missing")
            self.assertIsNone(r_missing["K3_base_drift"]["drift_total"])
            self.assertIsNone(r_missing["K2_cost_change"]["by_code"].get("x"))
            # stale date in file payload
            (state / "holdings_daily_2026-12-18.json").write_text(json.dumps({
                "date": "2026-12-17", "eod": True, "holdings": []}), encoding="utf-8")
            r_stale = MK.compute_manual_kpi("2026-12-18", state, root=None)
            self.assertEqual(r_stale["status"], "input_stale")
            self.assertIsNone(r_stale["K3_base_drift"]["drift_total"])
            # real zero holdings is distinct from missing
            (state / "holdings_daily_2026-12-18.json").write_text(json.dumps({
                "date": "2026-12-18", "eod": True, "holdings": []}), encoding="utf-8")
            (state / "holdings_daily_2026-12-17.json").write_text(json.dumps({
                "date": "2026-12-17", "eod": True,
                "holdings": [{"code": "000001", "qty": 100, "cost": 10.0}]}),
                encoding="utf-8")
            r_zero = MK.compute_manual_kpi("2026-12-18", state, root=None)
            self.assertEqual(r_zero["status"], "ok")
            self.assertTrue(r_zero["snapshot"]["zero_holdings"])
            self.assertEqual(r_zero["K3_base_drift"]["drift_total"], -100)
            # incomplete rows -> input_incomplete/null
            (state / "holdings_daily_2026-12-18.json").write_text(json.dumps({
                "date": "2026-12-18", "eod": True,
                "holdings": [{"code": "000001", "qty": 100}]}), encoding="utf-8")
            r_inc = MK.compute_manual_kpi("2026-12-18", state, root=None)
            self.assertEqual(r_inc["status"], "input_incomplete")
            self.assertIsNone(r_inc["K3_base_drift"]["drift_total"])

    def test_h_diagnostics_blocked_data_and_weight_unchanged(self):
        base = ROOT / "t_io/validation/w51_engineering_repair_20261218/diagnostics"
        fp = json.loads((base / "factor_panel_diagnosis.json").read_text(encoding="utf-8"))
        st = json.loads((base / "stale_804_diagnosis.json").read_text(encoding="utf-8"))
        self.assertEqual(fp["status"], "BLOCKED_DATA")
        self.assertFalse(fp["production_weight_change_allowed"])
        self.assertFalse(fp["minimal_code_defect_found"])
        self.assertEqual(fp["panel_reported_end"], "2026-11-27")
        self.assertEqual(fp["ic_end"], "2026-11-19")
        self.assertEqual(st["freshness_observed"]["2026-12-17"]["stale_dropped"], 804)
        self.assertEqual(st["freshness_observed"]["2026-12-16"]["stale_dropped"], 4)
        self.assertEqual(st["freshness_observed"]["2026-12-18"]["stale_dropped"], 5)
        self.assertEqual(st["classification"], "DATA_SOURCE_COVERAGE_CHANGE_NOT_CODE_DEFECT")
        self.assertIsNone(st["date_distribution"])
        self.assertIsNone(st["source_distribution"])
        self.assertEqual(st["date_and_source_distribution_status"], "BLOCKED_DATA_NOT_ARCHIVED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
