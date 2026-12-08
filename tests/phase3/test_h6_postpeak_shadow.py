# -*- coding: utf-8 -*-
"""H6 生产旁路影子：全临时目录、依赖注入，不触 GM/真实账本/通知。"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / "execution" / "auto"
for _path in (str(ROOT), str(AUTO)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from core import h6_postpeak_shadow as H6  # noqa: E402
from core.cost_model import FEE_SELL_STOCK  # noqa: E402
from oversold_gap_confirm import hooks as OscHooks  # noqa: E402

SOURCE = "2026-12-03"
ACTION = "2026-12-04"
DATES = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-12-01",
         "2026-12-02", "2026-12-03"]
# 末日之前另加一日，确保 slope5 的 previous slope5 足够 warmup。
ALL_DATES = ["2026-11-24"] + DATES
VALUES = [30, 60, 65, 70, 75, 80, 50]


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class Fixture:
    def __init__(self, root: Path, positions=None, source=SOURCE):
        self.root = Path(root)
        self.source = source
        self.book_dir = self.root / H6.BOOK_REL
        dates = list(ALL_DATES[:-1]) + [source]
        self.composite = {day: {"sent_ma": value, "comp": value}
                          for day, value in zip(dates, VALUES)}
        self.meta = {"schema": 2, "as_of": source, "target_status": "ready",
                     "rows": {"last": source},
                     "series_sha256": H6._digest(self.composite)}
        self.calendar_path = self.root / H6.CALENDAR_REL
        self.calendar = {"rows": [
            {"date": day, "open": 10, "high": 11, "low": 9, "close": 10.5}
            for day in dates], "forming": []}
        if positions is None:
            positions = {"600000": {"qty": 300, "entry_date": SOURCE,
                                     "entry_price": 9.5}}
        self.positions = positions
        self.rewrite_all()

    def rewrite_all(self):
        dump(self.root / H6.COMPOSITE_REL, self.composite)
        dump(self.root / H6.META_REL, self.meta)
        dump(self.calendar_path, self.calendar)
        dump(self.book_dir / "positions.json", {"open": self.positions})

    def refresh_meta(self):
        self.meta["series_sha256"] = H6._digest(self.composite)
        dump(self.root / H6.META_REL, self.meta)
        dump(self.root / H6.COMPOSITE_REL, self.composite)

    def create(self):
        return H6.create_eod_plans(self.source, root=self.root,
                                   now=self.source + "T16:30:00")

    def plan(self, arm="primary") -> dict:
        return load(self.root / H6.OUT_REL / "plans" / f"{self.source}.{arm}.json")

    def state(self, arm="primary") -> dict:
        return load(self.root / H6.OUT_REL / "state" / f"{arm}.json")

    def action(self, code="600000", arm="primary", action_date=ACTION) -> dict:
        spec = H6.ARM_BY_NAME[arm]
        event_id = H6.plan_event_id(spec, self.source, code, action_date)
        return load(H6._action_path(self.root, event_id))

    def run(self, *, action_date=ACTION, account=None, bars="default",
            live_bar="default", awaiting=(), morning="completed",
            mode="live", now=None):
        if account is None:
            account = {code: {"qty": rec["qty"], "available": rec["qty"], "cost": 9.5}
                       for code, rec in self.positions.items()}
        if bars == "default":
            bars = {code: {"open": 10.0, "eob": action_date + "T09:31:00",
                           "frequency": "60s"} for code in self.positions}
        if live_bar == "default":
            live_bar = {"open": 3000.0, "eob": action_date + "T09:31:00",
                        "frequency": "60s"}
        return H6.run_actions(
            action_date, root=self.root, book_dir=self.book_dir, mode=mode,
            account_positions=account, bars=bars, live_bar=live_bar,
            awaiting_codes=awaiting, morning_status=morning,
            now=now or action_date + "T10:00:00")

    def book_bytes(self) -> bytes:
        return (self.book_dir / "positions.json").read_bytes()


class TestGateParity(unittest.TestCase):
    def test_stage24_slope1_slope5_exact_parity_with_na_and_reset(self):
        from scripts.experiment import h2h6_postpeak_ab as Stage24
        values = [30, None, 65, 70, 69, 68, 67, 66, 65, 64, 20,
                  75, 74, None, 73, 72, 71, 70, 69]
        rows = [{"date": f"2026-10-{i + 1:02d}", "sent_ma": value}
                for i, value in enumerate(values)]
        for variant in ("slope1", "slope5"):
            with self.subTest(variant=variant):
                self.assertEqual(H6.gate_states(rows, "sent_ma", variant),
                                 Stage24.gate_states(rows, "sent_ma", variant))

    def test_mid60_boundaries_and_na(self):
        self.assertTrue(H6.zone_ok(40, "mid60"))
        self.assertTrue(H6.zone_ok(59.999, "mid60"))
        self.assertFalse(H6.zone_ok(60, "mid60"))
        self.assertFalse(H6.zone_ok(None, "mid60"))
        self.assertFalse(H6.zone_ok(float("nan"), "all"))


class TestEodPlans(unittest.TestCase):
    def test_freezes_provenance_pending_action_date_and_reentry_is_byte_identical(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            before = f.book_bytes()
            got = f.create()
            self.assertEqual(got["status"], "ready")
            for arm, variant, zone in (("primary", "slope1", "mid60"),
                                       ("reference", "slope5", "all")):
                plan = f.plan(arm)
                self.assertEqual(plan["variant"], variant)
                self.assertEqual(plan["zone"], zone)
                self.assertIsNone(plan["action_date"])
                self.assertEqual(plan["action_date_rule"],
                                 "next_trading_day_requires_live_bar_proof")
                self.assertFalse(plan["production_gate"])
                self.assertTrue(plan["gate"]["trigger"])
                self.assertIn("|PENDING|600000", plan["events"][0]["plan_event_id"])
                for name in ("composite", "meta", "calendar"):
                    self.assertTrue(Path(plan["inputs"][name]["path"]).is_file())
                    self.assertEqual(len(plan["inputs"][name]["sha256"]), 64)
                path = Path(got["arms"][arm]["path"])
                original = path.read_bytes()
                again = H6.create_eod_plans(SOURCE, root=f.root,
                                            now=SOURCE + "T17:00:00")
                self.assertTrue(again["arms"][arm]["idempotent"])
                self.assertEqual(path.read_bytes(), original)
            self.assertEqual(f.book_bytes(), before)
            self.assertFalse((f.root / H6.OUT_REL / "actions").exists())

    def test_reentry_survives_input_file_rewrite_with_same_semantics(self):
        """2026-12-08：EOD 期间 composite/meta/calendar/book 会被重写（timestamp/字节漂移）。

        若 plan_key 把文件级 sha256 纳入摘要，同一天第二次跑就误判 plan_payload_conflict
        锁死（12-07 首日即发生）。语义不变时重跑必须幂等、不得锁臂。
        """
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            path = f.root / H6.OUT_REL / "plans" / f"{SOURCE}.primary.json"
            original = path.read_bytes()
            # 模拟 EOD 重写：meta 加 generated_at（字节漂移）、calendar/book 原地重写。
            # 语义内容（series_sha256 / as_of / 账本 qty）完全不变。
            f.meta["generated_at"] = "2026-12-08T15:30:00"
            f.refresh_meta()                              # 重算 series_sha256 并重写 composite+meta
            dump(f.calendar_path, f.calendar)             # 重写 calendar（字节漂移）
            dump(f.book_dir / "positions.json", {"open": f.positions})  # 重写 book
            again = f.create()
            self.assertTrue(again["arms"]["primary"]["idempotent"], again)
            self.assertFalse(f.state()["locked"])
            self.assertEqual(path.read_bytes(), original, "计划文件不得被重写")

    def test_stale_na_and_future_inputs_are_no_action_without_plans(self):
        cases = ("meta_stale", "source_na", "composite_future",
                 "calendar_future", "calendar_stale")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td))
                if case == "meta_stale":
                    f.meta["as_of"] = "2026-12-02"
                    f.refresh_meta()
                elif case == "source_na":
                    f.composite[SOURCE]["sent_ma"] = None
                    f.refresh_meta()
                elif case == "composite_future":
                    f.composite[ACTION] = {"sent_ma": 49, "comp": 49}
                    f.refresh_meta()
                elif case == "calendar_future":
                    f.calendar["rows"].append({"date": ACTION, "open": 1, "high": 1,
                                               "low": 1, "close": 1})
                    dump(f.calendar_path, f.calendar)
                else:
                    f.calendar["rows"] = f.calendar["rows"][:-1]
                    dump(f.calendar_path, f.calendar)
                got = f.create()
                self.assertEqual(got["status"], "no_action")
                self.assertTrue(got.get("reason"))
                self.assertFalse((f.root / H6.OUT_REL / "plans").exists())

    def test_missing_or_corrupt_book_is_not_an_empty_book(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            book = root / H6.BOOK_REL / "positions.json"
            book.parent.mkdir(parents=True)
            with self.assertRaises(H6.ShadowInputError):
                H6.read_book_strict(root)
            book.write_text("{broken", encoding="utf-8")
            with self.assertRaises(H6.ShadowInputError):
                H6.read_book_strict(root)
            dump(book, {"open": {"600000": {"qty": "bad", "entry_date": SOURCE}}})
            with self.assertRaises(H6.ShadowInputError):
                H6.read_book_strict(root)

    def test_book_read_failure_is_no_action_not_empty_position(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            (f.book_dir / "positions.json").unlink()
            got = f.create()
            self.assertEqual(got["status"], "no_action")
            self.assertIn("json_unreadable", got["reason"])
            self.assertFalse((f.root / H6.OUT_REL / "plans").exists())
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            (f.book_dir / "positions.json").write_text("{broken", encoding="utf-8")
            got = f.run()
            self.assertEqual(got["status"], "no_action")
            self.assertIn("json_unreadable", got["reason"])
            self.assertFalse((f.root / H6.OUT_REL / "actions").exists())

    def test_plan_payload_conflict_never_overwrites_and_locks_arm(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            path = f.root / H6.OUT_REL / "plans" / f"{SOURCE}.primary.json"
            original = path.read_bytes()
            f.positions["600000"]["qty"] = 400
            dump(f.book_dir / "positions.json", {"open": f.positions})
            got = f.create()
            self.assertEqual(got["arms"]["primary"]["reason"],
                             "plan_payload_conflict_locked")
            self.assertEqual(path.read_bytes(), original)
            self.assertTrue(f.state()["locked"])

    def test_plan_tamper_with_reused_embedded_hash_still_locks(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            path = f.root / H6.OUT_REL / "plans" / f"{SOURCE}.primary.json"
            tampered = load(path)
            tampered["gate"]["value"] = 999
            dump(path, tampered)
            preserved = path.read_bytes()
            got = f.create()
            self.assertEqual(got["arms"]["primary"]["reason"],
                             "plan_payload_conflict_locked")
            self.assertEqual(path.read_bytes(), preserved)
            self.assertTrue(f.state()["locked"])

    def test_eod_now_must_match_source_and_be_between_1500_and_2359(self):
        bad_cases = (
            ("2026-12-02T16:30:00", "eod_now_date_mismatch"),
            (ACTION + "T16:30:00", "eod_now_date_mismatch"),
            (SOURCE + "T14:59:59", "outside_eod_window"),
        )
        for now, reason in bad_cases:
            with self.subTest(now=now), tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td))
                got = H6.create_eod_plans(SOURCE, root=f.root, now=now)
                self.assertEqual(got["status"], "no_action")
                self.assertEqual(got["reason"], reason)
                self.assertFalse((f.root / H6.OUT_REL / "plans").exists())
        for now in (SOURCE + "T15:00:00", SOURCE + "T23:59:59"):
            with self.subTest(valid_now=now), tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td))
                got = H6.create_eod_plans(SOURCE, root=f.root, now=now)
                self.assertEqual(got["status"], "ready")


class TestActions(unittest.TestCase):
    def test_half_round_lot_table(self):
        for qty, expected in ((100, 0), (150, 0), (200, 100), (300, 100), (16300, 8100)):
            with self.subTest(qty=qty), tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td), {"600000": {"qty": qty, "entry_date": SOURCE,
                                                   "entry_price": 9.5}})
                f.create()
                result = f.run()
                action = f.action()
                self.assertEqual(action["half_qty"], expected)
                self.assertEqual(action["base_qty"], qty)
                if expected:
                    self.assertEqual(action["status"], "recorded")
                    self.assertEqual(action["shadow_qty_after"], qty - expected)
                    self.assertEqual(action["hypothetical_event"]["qty"], expected)
                else:
                    self.assertEqual(action["status"], "skipped")
                    self.assertEqual(action["skip_reason"], "insufficient_round_lot")
                    self.assertIsNone(action["hypothetical_event"])
                self.assertEqual(result["production_gate"], False)

    def test_four_way_clamp_tplus1_awaiting_and_account_extra(self):
        positions = {
            "600000": {"qty": 1000, "entry_date": SOURCE, "entry_price": 9},
            "600001": {"qty": 500, "entry_date": SOURCE, "entry_price": 9},
            "600002": {"qty": 500, "entry_date": ACTION, "entry_price": 9},
            "600003": {"qty": 500, "entry_date": SOURCE, "entry_price": 9},
        }
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td), positions)
            f.create()
            account = {
                "600000": {"qty": 300, "available": 200},
                "600001": {"qty": 500, "available": 500},
                "600002": {"qty": 500, "available": 0},
                # 600003 账本有、账户无：base=0；账户额外 600004 无计划，不得生成事件。
                "600004": {"qty": 900, "available": 900},
            }
            before = f.book_bytes()
            f.run(account=account, awaiting=["600001"])
            clamped = f.action("600000")
            self.assertEqual((clamped["book_qty"], clamped["account_qty"],
                              clamped["account_available"], clamped["shadow_qty_before"],
                              clamped["base_qty"], clamped["half_qty"]),
                             (1000, 300, 200, 1000, 200, 100))
            self.assertEqual(f.action("600001")["skip_reason"],
                             "morning_sell_awaiting_code")
            self.assertEqual(f.action("600002")["skip_reason"],
                             "t_plus_1_or_same_day_buy")
            self.assertEqual(f.action("600003")["skip_reason"],
                             "account_or_shadow_quantity_zero")
            self.assertFalse(H6._action_path(
                f.root, H6.plan_event_id(H6.ARM_BY_NAME["primary"], SOURCE,
                                         "600004", ACTION)).exists())
            self.assertEqual(f.book_bytes(), before)

    def test_only_legal_first_60s_open_can_be_shadow_fill_price(self):
        positions = {code: {"qty": 300, "entry_date": SOURCE, "entry_price": 9}
                     for code in ("600000", "600001", "600002", "600003", "600004")}
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td), positions)
            f.create()
            bars = {
                "600000": {"open": 10, "eob": ACTION + "T09:31:00", "frequency": "60s"},
                "600001": {"open": float("nan"), "eob": ACTION + "T09:31:00",
                           "frequency": "60s"},
                "600002": {"open": 0, "eob": ACTION + "T09:31:00", "frequency": "60s"},
                # 600003 完全缺棒；600004 只有 09:32 棒，二者均不可成交。
                "600004": {"open": 12, "eob": ACTION + "T09:32:00", "frequency": "60s"},
            }
            f.run(bars=bars)
            self.assertEqual(f.action("600000")["price"],
                             {"open": 10.0, "source": "first_60s_bar_open",
                              "observed_at": ACTION + "T09:31:00"})
            self.assertEqual(f.action("600000")["status"], "recorded")
            for code in ("600001", "600002", "600003", "600004"):
                action = f.action(code)
                self.assertEqual(action["status"], "skipped")
                self.assertIsNone(action["price"])
                self.assertIsNone(action["hypothetical_event"])
            self.assertEqual(f.action("600003")["skip_reason"],
                             "missing_first_60s_bar_or_suspended")
            self.assertEqual(f.action("600004")["skip_reason"],
                             "invalid_or_not_first_live_bar")

    def test_history_adapter_selects_first_today_bar_not_previous_or_latest(self):
        rows = [
            {"symbol": "SHSE.600000", "eob": "2026-12-03 15:00:00", "open": 99},
            {"symbol": "SHSE.600000", "eob": ACTION + " 09:32:00", "open": 11},
            {"symbol": "SHSE.600000", "eob": ACTION + " 09:31:00", "open": 10},
            {"symbol": "SHSE.000001", "eob": ACTION + " 09:31:00", "open": 3000},
        ]
        bars = H6.history_open_bars(rows, {"SHSE.600000": "600000",
                                           "SHSE.000001": "INDEX_SH000001"}, ACTION)
        self.assertEqual(bars["600000"]["open"], 10)
        self.assertTrue(bars["600000"]["eob"].startswith(ACTION + "T09:31"))

    def test_morning_uncertainty_backtest_weekend_and_missing_proof_global_no_action(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            before = f.book_bytes()
            for status in ("pending", "unknown", "gaveup"):
                got = f.run(morning=status)
                self.assertEqual(got["status"], "no_action")
                self.assertIn("global_no_action", got["reason"])
            self.assertEqual(f.run(mode="backtest")["reason"], "mode_not_live")
            self.assertEqual(f.run(action_date="2026-12-05")["reason"],
                             "weekend_requires_no_action")
            self.assertEqual(f.run(live_bar=None)["reason"],
                             "live_60s_bar_proof_missing")
            self.assertFalse((f.root / H6.OUT_REL / "actions").exists())
            self.assertEqual(f.book_bytes(), before)

    def test_future_old_and_changed_calendar_plans_no_action(self):
        with tempfile.TemporaryDirectory() as td:
            future = Fixture(Path(td), source="2026-12-07")
            future.create()
            got = future.run(action_date=ACTION)
            self.assertEqual(got["status"], "no_action")
            reasons = [s["reason"] for arm in got["arms"].values() for s in arm["skips"]]
            self.assertIn("future_or_same_day_plan", reasons)
            self.assertFalse((future.root / H6.OUT_REL / "actions").exists())
        with tempfile.TemporaryDirectory() as td:
            old = Fixture(Path(td))
            old.create()
            got = old.run(action_date="2026-12-07", now=ACTION + "T10:00:00")
            self.assertEqual(got["reason"], "action_date_is_not_current_live_day")
            got = old.run(action_date="2026-12-07", now="2026-12-07T10:00:00")
            reasons = [s["reason"] for arm in got["arms"].values() for s in arm["skips"]]
            self.assertIn("old_plan_or_uncertain_holiday_calendar", reasons)
            # 合法次日若缓存新增完成日，冻结日历哈希仍使计划闭锁。
            old.calendar["rows"].append({"date": ACTION, "open": 1, "high": 1,
                                         "low": 1, "close": 1})
            dump(old.calendar_path, old.calendar)
            got = old.run(action_date=ACTION, now=ACTION + "T10:00:00")
            self.assertEqual(got["status"], "no_action")
            reasons = [s["reason"] for arm in got["arms"].values() for s in arm["skips"]]
            self.assertTrue(any("calendar_changed" in r for r in reasons))

    def test_tampered_plan_direct_run_locks_only_its_arm_and_create_stays_locked(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            path = f.root / H6.OUT_REL / "plans" / f"{SOURCE}.primary.json"
            original = path.read_bytes()
            tampered = load(path)
            tampered["events"] = []
            dump(path, tampered)
            tampered_bytes = path.read_bytes()
            got = f.run()
            self.assertEqual(got["status"], "recorded")
            self.assertTrue(any(s["reason"] == "invalid_plan_locked"
                                for s in got["arms"]["primary"]["skips"]))
            self.assertEqual(got["arms"]["primary"]["actions"], [])
            self.assertTrue(f.state("primary")["locked"])
            self.assertFalse(f.state("reference")["locked"])
            self.assertEqual(f.action(arm="reference")["status"], "recorded")
            primary_actions = f.root / H6.OUT_REL / "actions" / "primary"
            self.assertEqual(list(primary_actions.glob("*.json"))
                             if primary_actions.exists() else [], [])
            created = f.create()
            self.assertEqual(created["arms"]["primary"]["status"], "no_action")
            self.assertEqual(created["arms"]["primary"]["reason"], "arm_locked")
            self.assertTrue(created["arms"]["primary"]["locked"])
            self.assertNotIn("idempotent", created["arms"]["primary"])
            self.assertTrue(created["arms"]["reference"]["idempotent"])
            self.assertEqual(path.read_bytes(), tampered_bytes)
            self.assertNotEqual(path.read_bytes(), original)

    def test_recomputed_plan_hash_cannot_bypass_fixed_arm_spec(self):
        changes = (("arm", "reference"), ("field", "comp"),
                   ("variant", "slope5"), ("zone", "all"),
                   ("source_date", "2026-12-02"), ("plan_id", "forged"))
        for field, value in changes:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td))
                f.create()
                path = f.root / H6.OUT_REL / "plans" / f"{SOURCE}.primary.json"
                tampered = load(path)
                tampered[field] = value
                stable = {k: v for k, v in tampered.items()
                          if k not in ("plan_key", "available_at")}
                tampered["plan_key"] = H6._digest(stable)
                dump(path, tampered)
                got = f.run()
                self.assertTrue(f.state("primary")["locked"])
                self.assertTrue(any(s["reason"] == "invalid_plan_locked"
                                    for s in got["arms"]["primary"]["skips"]))
                self.assertEqual(got["arms"]["primary"]["actions"], [])
                self.assertEqual(f.action(arm="reference")["status"], "recorded")

    def test_create_with_both_arms_locked_is_global_no_action(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            paths = {arm: f.root / H6.OUT_REL / "plans" / f"{SOURCE}.{arm}.json"
                     for arm in ("primary", "reference")}
            original = {arm: path.read_bytes() for arm, path in paths.items()}
            for arm in ("primary", "reference"):
                state = f.state(arm)
                state["locked"] = True
                dump(f.root / H6.OUT_REL / "state" / f"{arm}.json", state)
            got = f.create()
            self.assertEqual(got["status"], "no_action")
            for arm in ("primary", "reference"):
                self.assertEqual(got["arms"][arm]["status"], "no_action")
                self.assertEqual(got["arms"][arm]["reason"], "arm_locked")
                self.assertTrue(got["arms"][arm]["locked"])
                self.assertEqual(paths[arm].read_bytes(), original[arm])

    def test_reentry_does_not_reduce_twice_and_next_plan_uses_virtual_remainder(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td), {"600000": {"qty": 1600, "entry_date": SOURCE,
                                               "entry_price": 9}})
            f.create()
            f.run()
            first = f.action()
            self.assertEqual((first["half_qty"], first["shadow_qty_after"]), (800, 800))
            state_before = f.state()
            again = f.run(now=ACTION + "T10:00:01")
            committed = [a for a in again["arms"]["primary"]["actions"]
                         if a["event_id"] == first["event_id"]][0]
            self.assertTrue(committed["idempotent"])
            self.assertEqual(f.state()["positions"]["600000"]["shadow_qty"], 800)
            self.assertEqual(f.state()["actions"], state_before["actions"])
            self.assertEqual(f.action(), first)

            # 周五形成下一臂计划，周一动作仍从该 arm 的 800 股虚拟余量继续。
            f.composite[ACTION] = {"sent_ma": 45, "comp": 45}
            f.meta.update(as_of=ACTION, rows={"last": ACTION})
            f.refresh_meta()
            f.calendar["rows"].append({"date": ACTION, "open": 1, "high": 1,
                                       "low": 1, "close": 1})
            dump(f.calendar_path, f.calendar)
            f.source = ACTION
            second_plan = f.create()
            self.assertEqual(second_plan["arms"]["primary"]["status"], "ready")
            f.run(action_date="2026-12-07", now="2026-12-07T10:00:00")
            second = f.action(action_date="2026-12-07")
            self.assertEqual((second["shadow_qty_before"], second["half_qty"],
                              second["shadow_qty_after"]), (800, 400, 400))
            self.assertEqual(first["shadow_qty_after"], 800, "前一动作文件不回写")

    def test_action_payload_conflict_preserves_original_and_locks_future_actions(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            f.run()
            path = H6._action_path(f.root, f.action()["event_id"])
            original = path.read_bytes()
            bars = {"600000": {"open": 11, "eob": ACTION + "T09:31:00",
                               "frequency": "60s"}}
            got = f.run(bars=bars)
            self.assertTrue(any(a.get("reason") == "action_payload_conflict_locked"
                                for a in got["arms"]["primary"]["skips"]))
            self.assertEqual(path.read_bytes(), original)
            self.assertTrue(f.state()["locked"])
            locked = f.run()
            self.assertTrue(any(s["reason"] == "arm_locked"
                                for s in locked["arms"]["primary"]["skips"]))

    def test_action_tamper_with_reused_embedded_hash_still_locks(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            f.run()
            path = H6._action_path(f.root, f.action()["event_id"])
            tampered = load(path)
            tampered["half_qty"] = 99900
            dump(path, tampered)
            preserved = path.read_bytes()
            got = f.run()
            self.assertTrue(any(a.get("reason") == "action_payload_conflict_locked"
                                for a in got["arms"]["primary"]["skips"]))
            self.assertEqual(path.read_bytes(), preserved)
            self.assertTrue(f.state()["locked"])

    def test_two_arms_have_independent_files_and_no_combined_nav(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            f.run()
            primary = f.action(arm="primary")
            reference = f.action(arm="reference")
            self.assertNotEqual(primary["event_id"], reference["event_id"])
            self.assertNotEqual(H6._action_path(f.root, primary["event_id"]),
                                H6._action_path(f.root, reference["event_id"]))
            self.assertEqual(f.state("primary")["variant"], "slope1")
            self.assertEqual(f.state("reference")["variant"], "slope5")
            self.assertEqual(primary["incremental_fee"],
                             100 * 10 * FEE_SELL_STOCK)
            self.assertEqual(primary["incremental_mtm"], -primary["incremental_fee"])
            marked = H6.mark_events(ACTION, root=f.root, book_dir=f.book_dir,
                                    current_marks={"600000": 9}, now=ACTION + "T10:01:00")
            self.assertEqual(marked["status"], "marked")
            self.assertNotIn("portfolio_nav", marked)
            self.assertNotIn("mdd", marked)
            self.assertAlmostEqual(marked["arms"]["primary"][0]["incremental_mtm"],
                                   100 - primary["incremental_fee"])
            marked_payload = load(Path(marked["arms"]["primary"][0]["path"]))
            self.assertTrue(marked_payload["observed_at"].startswith(ACTION + "T"))
            dump(f.book_dir / "positions.json", {"open": {}})
            exited = H6.mark_events("2026-12-07", root=f.root, book_dir=f.book_dir,
                                    current_marks={"600000": 9},
                                    now="2026-12-07T10:01:00")
            self.assertIsNone(exited["arms"]["primary"][0]["incremental_mtm"])
            self.assertEqual(exited["arms"]["primary"][0]["reason"],
                             "real_position_exited")
            mark_path = Path(exited["arms"]["primary"][0]["path"])
            mark_original = mark_path.read_bytes()
            conflict = H6.mark_events("2026-12-07", root=f.root, book_dir=f.book_dir,
                                      current_marks={"600000": 8},
                                      now="2026-12-07T10:02:00")
            self.assertEqual(conflict["arms"]["primary"][0]["reason"],
                             "mark_payload_conflict_locked")
            self.assertEqual(mark_path.read_bytes(), mark_original)
            self.assertTrue(f.state()["locked"])
            locked = H6.mark_events("2026-12-08", root=f.root, book_dir=f.book_dir,
                                    current_marks={"600000": 8},
                                    now="2026-12-08T10:02:00")
            self.assertEqual(locked["arms"]["primary"][0]["reason"], "arm_locked")

    def test_mark_rejects_before_action_future_date_and_observation_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            f = Fixture(Path(td))
            f.create()
            f.run()
            marks_dir = f.root / H6.OUT_REL / "marks"
            before = H6.mark_events(SOURCE, root=f.root, book_dir=f.book_dir,
                                    current_marks={"600000": 9},
                                    now=SOURCE + "T10:00:00")
            self.assertEqual(before["status"], "no_action")
            self.assertTrue(all(rec["reason"] == "mark_before_action_date"
                                for records in before["arms"].values() for rec in records))
            for mark_date, now in (("2026-12-07", ACTION + "T10:00:00"),
                                   (ACTION, SOURCE + "T16:00:00")):
                with self.subTest(mark_date=mark_date, now=now):
                    got = H6.mark_events(mark_date, root=f.root, book_dir=f.book_dir,
                                         current_marks={"600000": 9}, now=now)
                    self.assertEqual(got["status"], "no_action")
                    self.assertEqual(got["reason"], "mark_now_date_mismatch")
                    self.assertEqual(got["arms"], {})
            self.assertFalse(marks_dir.exists())

    def test_atomic_write_failure_preserves_old_json_and_cleans_tmp(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / H6.OUT_REL / "state" / "atomic.json"
            H6.atomic_write_json(target, {"ok": True})
            original = target.read_bytes()
            with mock.patch("core.h6_postpeak_shadow.os.replace", side_effect=OSError("boom")):
                with self.assertRaises(OSError):
                    H6.atomic_write_json(target, {"ok": False})
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])
            with self.assertRaises(ValueError):
                H6.atomic_write_json(target, {"bad": float("nan")})
            self.assertEqual(target.read_bytes(), original)


class _ReadOnlyGateway:
    def __init__(self, positions):
        self.positions = positions
        self.calls = 0

    def get_positions(self):
        self.calls += 1
        return self.positions

    def __getattr__(self, name):
        raise AssertionError("影子不得调用网关方法: " + name)


class _FakeGm:
    ADJUST_PREV = 1

    def __init__(self, history_rows, current_rows):
        self.history_rows = history_rows
        self.current_rows = current_rows
        self.history_calls = 0
        self.current_calls = 0

    def history(self, **kwargs):
        self.history_calls += 1
        self.last_history = kwargs
        return self.history_rows

    def current(self, **kwargs):
        self.current_calls += 1
        self.last_current = kwargs
        return self.current_rows


class _ShadowRuntime:
    def __init__(self, f: Fixture, history_rows, current_rows):
        self.book_dir = str(f.book_dir)
        self.gm = _FakeGm(history_rows, current_rows)
        self.fake_gateway = _ReadOnlyGateway(
            {"600000": {"qty": 300, "available": 300, "cost": 9.5}})
        self.calls = []
        self.logs = []

    def is_live(self, context):
        return True

    def gateway(self, context):
        return self.fake_gateway

    def sdk_call(self, desc, fn, *args, **kwargs):
        self.calls.append(desc)
        return fn(*args, **kwargs)

    def code_to_gm(self, code):
        return ("SHSE." if code.startswith("6") else "SZSE.") + code

    def log(self, message):
        self.logs.append(str(message))

    def risk(self, *args, **kwargs):
        raise AssertionError("影子不得调用通知/风控")

    def audit(self, *args, **kwargs):
        raise AssertionError("影子不得写生产审计")


class TestHookReadOnlyAdapter(unittest.TestCase):
    def tearDown(self):
        OscHooks.reset_day(ACTION)

    def test_missing_first_bar_never_uses_current_open_or_pollutes_book(self):
        for missing_stock_bar in (False, True):
            with self.subTest(missing_stock_bar=missing_stock_bar), \
                    tempfile.TemporaryDirectory() as td:
                f = Fixture(Path(td))
                f.create()
                before = f.book_bytes()
                history = [{"symbol": "SHSE.000001", "eob": ACTION + " 09:31:00",
                            "open": 3000}]
                if not missing_stock_bar:
                    history.extend([
                        {"symbol": "SHSE.600000", "eob": ACTION + " 09:32:00", "open": 11},
                        {"symbol": "SHSE.600000", "eob": ACTION + " 09:31:00", "open": 10},
                    ])
                # 即使 SDK 能给出正数 current.open，适配器也绝不能读取或用于成交。
                rt = _ShadowRuntime(f, history,
                                    [{"symbol": "SHSE.600000", "open": 12}])
                OscHooks.reset_day(ACTION)
                OscHooks._STATE["morning"] = True
                OscHooks._STATE["morning_cash"] = {"shadow_status": "completed",
                                                   "awaiting_codes": []}
                result = OscHooks.run_h6_postpeak_shadow(
                    rt, object(), datetime(2026, 12, 4, 10, 0), ACTION)
                action = f.action()
                self.assertEqual(result["status"],
                                 "no_action" if missing_stock_bar else "recorded")
                self.assertEqual(action["status"],
                                 "skipped" if missing_stock_bar else "recorded")
                if missing_stock_bar:
                    self.assertIsNone(action["price"])
                    self.assertIsNone(action["hypothetical_event"])
                else:
                    self.assertEqual(action["price"],
                                     {"open": 10.0, "source": "first_60s_bar_open",
                                      "observed_at": ACTION + "T09:31:00"})
                self.assertEqual(rt.gm.history_calls, 1)
                self.assertEqual(rt.gm.current_calls, 0)
                self.assertEqual(rt.fake_gateway.calls, 1)
                self.assertEqual(rt.calls[0], "osc_h6_shadow_positions")
                self.assertEqual(f.book_bytes(), before)
                self.assertEqual([p.name for p in f.book_dir.iterdir()], ["positions.json"])
                self.assertFalse((f.book_dir / f"fills_{ACTION}.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
