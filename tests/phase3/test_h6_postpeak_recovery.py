# -*- coding: utf-8 -*-
"""H6 恢复工具测试：全部文件位于 tempfile，绝不诊断/修改真实生产 state。"""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import h6_postpeak_shadow as H6  # noqa: E402
from scripts import h6_postpeak_recovery as R  # noqa: E402


def dump(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


class RecoveryFixture:
    """两臂锁定 + 12-08/12-09 四份当前语义自洽计划，但无历史冲突载荷。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.state_dir = self.root / "out" / "state"
        self.plan_dir = self.root / "out" / "plans"
        for arm in R.ARMS:
            spec = H6.ARM_BY_NAME[arm]
            dump(self.state_path(arm), {
                "schema": H6.SCHEMA, "arm": arm, "variant": spec["variant"],
                "zone": spec["zone"], "production_gate": False,
                "locked": True, "lock_reason": "plan_payload_conflict",
                "updated_at": "2026-12-09T17:58:59",
                "positions": {"600000": {"shadow_qty": 800}},
                "actions": {"sentinel": {"arm": arm}},
            })
            for source_date in ("2026-12-08", "2026-12-09"):
                self._write_plan(arm, source_date)

    def state_path(self, arm: str) -> Path:
        return self.state_dir / f"{arm}.json"

    def _write_plan(self, arm: str, source_date: str) -> None:
        spec = H6.ARM_BY_NAME[arm]
        stable = {
            "schema": H6.SCHEMA,
            "plan_id": "|".join((arm, spec["variant"], spec["zone"],
                                 source_date, H6.PENDING)),
            "arm": arm, "field": spec["field"], "variant": spec["variant"],
            "zone": spec["zone"], "source_date": source_date, "as_of": source_date,
            "action_date": None,
            "action_date_rule": "next_trading_day_requires_live_bar_proof",
            "calendar_fallback_rule": "one_calendar_day_or_friday_to_monday_only",
            "status": "no_action", "reason": "gate_not_triggered_or_zone_excluded",
            "production_gate": False,
            "gate": {"date": source_date, "trigger": False, "value": 50},
            "events": [],
            # 易变溯源字段不得进入当前语义 plan_key。
            "inputs": {"book": {"path": f"fixture-{source_date}", "sha256": "0" * 64}},
        }
        plan = dict(stable)
        plan["plan_key"] = H6._digest({key: value for key, value in stable.items()
                                      if key != "inputs"})
        plan["available_at"] = source_date + "T15:36:22"
        dump(self.plan_dir / f"{source_date}.{arm}.json", plan)

    def snapshot(self) -> dict[str, bytes]:
        return {str(path.relative_to(self.root)): path.read_bytes()
                for path in self.root.rglob("*") if path.is_file()}


class RecoveryTestCase(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.fixture = RecoveryFixture(self.root / "fixture")
        self.report_path = self.root / "reports" / "recovery.json"

    def tearDown(self):
        self.tempdir.cleanup()

    def run_cli(self, *args: str) -> tuple[int, dict]:
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = R.main(list(args))
        return code, json.loads(stdout.getvalue())

    def apply_args(self, arm="primary", expected=None, reason="人工复核：仅恢复临时夹具") -> list[str]:
        if expected is None:
            expected = R._sha256_bytes(self.fixture.state_path(arm).read_bytes())
        return [
            "--state", str(self.fixture.state_dir),
            "--plan-dir", str(self.fixture.plan_dir),
            "--report", str(self.report_path),
            "--backup-dir", str(self.root / "backups"),
            "--apply", "--arm", arm,
            "--expected-state-sha256", expected,
            "--reason", reason,
            "--allow-production-state",
        ]

    def test_default_dry_run_diagnoses_without_any_filesystem_write(self):
        before = self.fixture.snapshot()
        code, report = self.run_cli(
            "--state", str(self.fixture.state_dir),
            "--plan-dir", str(self.fixture.plan_dir),
        )
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "dry_run")
        self.assertEqual(report["mode"], "dry-run")
        self.assertTrue(report["manual_review_required"])
        self.assertEqual(set(report["arms"]), set(R.ARMS))
        self.assertEqual(report["writes"],
                         {"state": False, "backup": False, "report": False})
        self.assertEqual(self.fixture.snapshot(), before)
        self.assertFalse(self.report_path.exists())
        self.assertFalse((self.root / "backups").exists())

    def test_explicit_dry_run_report_is_the_only_new_file(self):
        before = self.fixture.snapshot()
        code, report = self.run_cli(
            "--state", str(self.fixture.state_dir),
            "--plan-dir", str(self.fixture.plan_dir),
            "--report", str(self.report_path),
        )
        self.assertEqual(code, 0, report)
        self.assertEqual(load(self.report_path)["status"], "dry_run")
        self.assertEqual(self.fixture.snapshot(), before)
        self.assertFalse((self.root / "backups").exists())

    def test_production_path_apply_is_refused_before_diagnosis(self):
        # 仅构造生产路径以验证闸门；mock 确保连诊断函数都不会被调用。
        with mock.patch.object(R, "diagnose", side_effect=AssertionError("不得读取生产 state")):
            code, report = self.run_cli(
                "--state", str(R.PRODUCTION_STATE_DIR),
                "--report", str(self.report_path),
                "--apply", "--arm", "primary",
                "--expected-state-sha256", "0" * 64,
                "--reason", "生产闸门测试，不执行恢复",
            )
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"]["code"], "production_state_apply_refused")
        self.assertFalse(self.report_path.exists() and load(self.report_path)["status"] == "recovered")

    def test_expected_full_file_hash_mismatch_never_backs_up_or_writes_state(self):
        path = self.fixture.state_path("primary")
        before = path.read_bytes()
        code, report = self.run_cli(*self.apply_args(expected="0" * 64))
        self.assertEqual(code, 2)
        self.assertEqual(report["error"]["code"], "expected_state_sha256_mismatch")
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(load(path)["locked"])
        self.assertNotIn("backup", report)
        self.assertFalse((self.root / "backups").exists())
        self.assertEqual(load(self.report_path)["error"]["code"],
                         "expected_state_sha256_mismatch")

    def test_apply_requires_single_arm_and_nonempty_human_reason(self):
        full = self.apply_args()
        cases = []
        without_arm = list(full)
        index = without_arm.index("--arm")
        del without_arm[index:index + 2]
        cases.append((without_arm, "arm_required"))
        without_reason = list(full)
        index = without_reason.index("--reason")
        del without_reason[index:index + 2]
        cases.append((without_reason, "reason_required"))
        blank_reason = list(full)
        blank_reason[blank_reason.index("--reason") + 1] = "   "
        cases.append((blank_reason, "reason_required"))
        for args, expected_error in cases:
            with self.subTest(expected_error=expected_error, args=args):
                before = self.fixture.snapshot()
                code, report = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(report["error"]["code"], expected_error)
                self.assertEqual(self.fixture.snapshot(), before)
        self.assertFalse((self.root / "backups").exists())

    def test_apply_requires_explicit_production_authorization_switch(self):
        args = self.apply_args()
        args.remove("--allow-production-state")
        before = self.fixture.snapshot()
        code, report = self.run_cli(*args)
        self.assertEqual(code, 2)
        self.assertEqual(report["error"]["code"], "allow_production_state_required")
        self.assertEqual(self.fixture.snapshot(), before)

    def test_successful_single_arm_backup_atomic_write_and_reload_verification(self):
        primary_path = self.fixture.state_path("primary")
        reference_path = self.fixture.state_path("reference")
        original = primary_path.read_bytes()
        original_reference = reference_path.read_bytes()
        before = load(primary_path)
        expected = R._sha256_bytes(original)
        code, report = self.run_cli(*self.apply_args(expected=expected))
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "recovered")
        recovered = load(primary_path)
        self.assertFalse(recovered["locked"])
        self.assertIsNone(recovered["lock_reason"])
        self.assertEqual(recovered["positions"], before["positions"])
        self.assertEqual(recovered["actions"], before["actions"])
        self.assertEqual(reference_path.read_bytes(), original_reference,
                         "不得自动解锁另一臂")
        self.assertTrue(load(reference_path)["locked"])

        backup = report["backup"]
        backup_path = Path(backup["backup"]["path"])
        manifest_path = Path(backup["manifest_path"])
        self.assertEqual(backup_path.read_bytes(), original)
        self.assertEqual(backup["original"]["sha256"], expected)
        self.assertEqual(backup["backup"]["sha256"], expected)
        self.assertEqual(Path(backup["original"]["path"]), primary_path.resolve())
        self.assertTrue(backup["created_at"])
        manifest = load(manifest_path)
        self.assertEqual(manifest["original"]["sha256"], expected)
        self.assertEqual(manifest["original"]["path"], str(primary_path.resolve()))
        self.assertEqual(manifest["backup"]["path"], str(backup_path.resolve()))
        self.assertTrue(manifest["created_at"])
        self.assertEqual(manifest["reason"], "人工复核：仅恢复临时夹具")
        verification = report["post_write_verification"]
        self.assertTrue(verification["reloaded"])
        self.assertTrue(verification["unrelated_fields_preserved"])
        self.assertEqual(verification["actual_sha256"], R._sha256_bytes(primary_path.read_bytes()))
        self.assertFalse(list(primary_path.parent.glob("*.tmp")))
        self.assertEqual(load(self.report_path)["status"], "recovered")

    def test_self_consistent_plans_with_unknown_history_still_need_explicit_apply(self):
        args = self.apply_args()
        args.remove("--apply")  # 即使其他授权参数齐全，缺 --apply 也只能 dry-run。
        original = self.fixture.state_path("primary").read_bytes()
        code, report = self.run_cli(*args)
        self.assertEqual(code, 0, report)
        primary = report["arms"]["primary"]
        self.assertEqual(primary["plan_count"], 2)
        self.assertTrue(primary["all_plans_current_semantics_self_consistent"])
        self.assertEqual(primary["historical_conflict_payload"]["status"], "missing")
        self.assertTrue(primary["manual_review_required"])
        self.assertFalse(primary["root_cause_determined"])
        self.assertFalse(primary["automatic_false_lock_proof"])
        self.assertEqual(primary["interpretation"],
                         "current_plan_self_consistency_does_not_prove_historical_false_lock")
        self.assertEqual(report["status"], "dry_run")
        self.assertEqual(self.fixture.state_path("primary").read_bytes(), original)
        self.assertTrue(load(self.fixture.state_path("primary"))["locked"])
        self.assertFalse((self.root / "backups").exists())

    def test_atomic_replace_failure_preserves_original_state(self):
        path = self.fixture.state_path("primary")
        original = path.read_bytes()
        real_replace = os.replace

        def fail_only_state_replace(src, dst):
            if Path(dst).resolve() == path.resolve():
                raise OSError("injected atomic replace failure")
            return real_replace(src, dst)

        with mock.patch.object(R.os, "replace", side_effect=fail_only_state_replace):
            code, report = self.run_cli(*self.apply_args())
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(load(path)["locked"])
        self.assertIn("backup", report)
        self.assertFalse(list(path.parent.glob("*.tmp")))

    def test_post_write_verification_failure_rolls_back_to_locked_original(self):
        path = self.fixture.state_path("primary")
        original = path.read_bytes()
        with mock.patch.object(R, "_verify_recovered_state",
                               side_effect=R.RecoveryError("injected_verify_failure")):
            code, report = self.run_cli(*self.apply_args())
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["error"]["code"], "injected_verify_failure")
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(load(path)["locked"])
        self.assertTrue(report["rollback"]["restored"])
        self.assertEqual(report["rollback"]["sha256"], R._sha256_bytes(original))

    def test_report_write_failure_rolls_back_recovered_state(self):
        path = self.fixture.state_path("primary")
        original = path.read_bytes()
        real_atomic_write = R._atomic_write_bytes

        def fail_only_report(target, raw):
            if Path(target).resolve() == self.report_path.resolve():
                raise OSError("injected report write failure")
            return real_atomic_write(target, raw)

        with mock.patch.object(R, "_atomic_write_bytes", side_effect=fail_only_report):
            code, report = self.run_cli(*self.apply_args())
        self.assertEqual(code, 2)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(path.read_bytes(), original)
        self.assertTrue(load(path)["locked"])
        self.assertTrue(report["rollback"]["restored"])
        self.assertEqual(report["recovery"]["status"], "rolled_back")

    def test_report_path_cannot_overwrite_any_arm_state(self):
        for arm in R.ARMS:
            with self.subTest(report_arm=arm):
                args = self.apply_args()
                args[args.index("--report") + 1] = str(self.fixture.state_path(arm))
                before = self.fixture.snapshot()
                code, report = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(report["error"]["code"], "report_must_not_overwrite_state")
                self.assertEqual(self.fixture.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
