# -*- coding: utf-8 -*-
"""gm_bridge/watcher.py 仓位告警改用账户真源（㉜ 修复）单测 —— 2026-11-13。**全离线**。

## 假告警是什么

watcher 的「仓位超限」告警原先用**本地估计仓**（初始现金 20 万 + 仅本进程
可见的成交）算仓位占比 ⇒ 2026-11-13 误报「佳驰科技市值占比 96% > 80%」，
而账户真源口径下该票约占 24%、总仓位约 71.8%。

## 修法钉什么

`_account_truth_today()`：读 BRIDGE_DIR 下今日 heartbeat 尾行
（含真实 cash 与全量持仓）⇒ (cash, {code: {qty,cost}})；文件缺失/读坏 ⇒ None。
`_track_position` 的告警改按真源算**账户总仓位**（Σqty×cost / (cash+Σqty×cost)）；
真源不可用 ⇒ 不告警（宁可缺一条，不可再发误导性假告警）；消息文案含「账户总仓位」。

⚠️ **刻意不 import watcher**：watcher 是长驻进程。本测试按标记从源码切出
「旁路风控」那一段再 exec —— 测真源码、零副作用（同 test_bridge_push_label 惯例）。

运行：python -m unittest tests.phase3.test_watcher_position_alarm_truth -v
"""
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from typing import Dict

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
from core.diag_metrics import swallow as _diag_swallow  # noqa: E402（P1-6 切片命名空间用）
_WATCHER_FP = _ROOT / "execution" / "auto" / "_gm" / "gm_bridge" / "watcher.py"
_SRC = _WATCHER_FP.read_text(encoding="utf-8")
_A = _SRC.index("# ── 旁路风控 ──")
_B = _SRC.index("# ── 心跳监控 ──")

# 11-13 真实账户快照（heartbeat 尾行口径）
_REAL_POSITIONS = {"SHSE.600629": {"qty": 6400, "cost": 15.5477},     # 99,505.28
                   "SZSE.300534": {"qty": 8200, "cost": 11.2471},     # 92,226.22
                   "SHSE.688708": {"qty": 2500, "cost": 36.7948}}     # 91,987.00
_REAL_MV = 6400 * 15.5477 + 8200 * 11.2471 + 2500 * 36.7948           # ≈ 283,718.5


class TestPositionAlarmTruth(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="watcher_truth_")
        self.addCleanup(self._cleanup)
        self.pushes = []

        def _record_push(*args):
            self.pushes.append(args)
            return True

        ns = {"os": os, "json": json, "time": time, "datetime": datetime,
              "Dict": Dict, "BRIDGE_DIR": self._tmp,
              "_push": _record_push,
              "_stock_label": lambda code: code,
              # 2026-11-23 P1-6：watcher 吞点已计数化（_swallow 引用），切片 exec 需补名
              "_swallow": _diag_swallow}
        exec(compile(_SRC[_A:_B], "watcher.py:risk_block", "exec"), ns)
        self.ns = ns

    def _cleanup(self):
        import shutil
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _write_heartbeat(self, rows):
        fp = os.path.join(self._tmp,
                          "heartbeat_%s.jsonl" % datetime.now().strftime("%Y-%m-%d"))
        with open(fp, "w", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def _buy_fill(self, code="688708", time_str=None):
        rec = {"event": "fill", "code": code,
               "side": "BUY", "qty": 100, "price": 37.0}
        if time_str is not None:
            rec["time"] = time_str
        self.ns["_track_position"](rec)

    @staticmethod
    def _snapshot(nav, snapshot_at=None, cash=50000.0, positions=None, ok=True):
        row = {"cash": cash, "positions": _REAL_POSITIONS if positions is None else positions,
               "account_nav": nav, "account_snapshot_ok": ok}
        if snapshot_at is not None:
            row["account_snapshot_at"] = snapshot_at
        return row

    def test_false_alarm_suppressed_with_account_truth(self):
        """真实 NAV 下总仓位约 70%，即使可用现金很低也不得按旧公式误报。"""
        self._write_heartbeat([
            {"cash": 10000.0, "positions": _REAL_POSITIONS, "account_nav": 400000.0},
            {"cash": 3147.2036, "positions": _REAL_POSITIONS,
             "account_nav": _REAL_MV / 0.70},
        ])
        self._buy_fill()
        self.assertEqual(self.pushes, [], "NAV 口径约 70% < 80%，必须忽略现金+成本旧口径")

    def test_cancel_frozen_cash_does_not_create_97_percent_alarm(self):
        """12-02：成本 99,267、现金 3,147 旧口径 96.9%；NAV 33 万时仅约 30%。"""
        pos = {"SHSE.603958": {"qty": 5900, "cost": 16.74}}
        self._write_heartbeat([{"cash": 3147.2036, "cash_frozen": 234746.0,
                                "positions": pos, "account_nav": 330000.0}])
        self._buy_fill("603958")
        self.assertEqual(self.pushes, [])

    def test_real_over_limit_still_alerts(self):
        """NAV 下成本估值仓位 >80% 仍告警，文案同时给出 NAV 与可用现金。"""
        nav = _REAL_MV / 0.85
        self._write_heartbeat([{"cash": 50000.0, "positions": _REAL_POSITIONS,
                                "account_nav": nav}])
        self._buy_fill()
        self.assertEqual(len(self.pushes), 1, "真超限必须告警")
        title, msg, color = self.pushes[0]
        self.assertEqual(title, "⚠️ 仓位超限")
        self.assertIn("账户总仓位", msg)
        self.assertIn("持仓按成本估值", msg)
        self.assertIn("账户NAV", msg)
        self.assertIn("可用现金", msg)
        self.assertIn("688708", msg)
        self.assertEqual(color, "orange")

    def test_missing_nav_never_falls_back_to_legacy_ratio(self):
        """旧心跳没有 NAV：可解析，但不得回退现金+成本公式告警。"""
        self._write_heartbeat([{"cash": 1000.0, "positions": _REAL_POSITIONS}])
        self._buy_fill()
        self.assertEqual(self.pushes, [])

    def test_no_heartbeat_no_alarm_no_crash(self):
        """heartbeat 缺失 ⇒ 真源不可用 ⇒ 不告警、不抛错（fail-silent，宁缺毋滥）。"""
        self._buy_fill()
        self.assertEqual(self.pushes, [])

    def test_malformed_last_line_no_alarm_no_crash(self):
        """heartbeat 尾行损坏 ⇒ 真源不可用 ⇒ 不告警、不抛错。"""
        fp = os.path.join(self._tmp,
                          "heartbeat_%s.jsonl" % datetime.now().strftime("%Y-%m-%d"))
        with open(fp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"cash": 50000.0, "positions": _REAL_POSITIONS,
                                "account_nav": 400000.0}) + "\n")
            f.write("{bad json line\n")
        self._buy_fill()
        self.assertEqual(self.pushes, [])

    def test_empty_positions_low_ratio_no_alarm(self):
        """真源无持仓（空仓）⇒ 0% < 80% ⇒ 不告警。"""
        self._write_heartbeat([{"cash": 400000.0, "positions": {}, "account_nav": 400000.0}])
        self._buy_fill()
        self.assertEqual(self.pushes, [])

    def test_new_snapshot_without_fill_alerts(self):
        """主循环共用的快照入口：没有新 fill，账户快照变为 81% 也必须告警。"""
        self._write_heartbeat([self._snapshot(
            _REAL_MV / 0.81, "2026-12-04T10:00:00")])
        self.ns["_check_position_snapshot"]()
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("触发来源：snapshot", self.pushes[0][1])
        self.assertIn("2026-12-04T10:00:00", self.pushes[0][1])

    def test_stale_fill_snapshot_defers_then_next_snapshot_alerts(self):
        """fill 时旧缓存不告警；缓存重写不算新快照，真正新快照必须补报。"""
        old = self._snapshot(_REAL_MV / 0.95, "2026-12-04T09:59:00")
        self._write_heartbeat([old])
        self._buy_fill(time_str="2026-12-04 10:00:00")
        self.assertEqual(self.pushes, [], "成交时 09:59 旧快照不得作为成交后依据")

        cached_rewrite = dict(old, time="2026-12-04 10:00:30")
        self._write_heartbeat([old, cached_rewrite])
        self.ns["_check_position_snapshot"]()
        self.assertEqual(self.pushes, [], "heartbeat.time 变化不代表账户快照已刷新")

        fresh = self._snapshot(_REAL_MV / 0.95, "2026-12-04T10:01:00")
        self._write_heartbeat([old, cached_rewrite, fresh])
        self.ns["_check_position_snapshot"]()
        self.assertEqual(len(self.pushes), 1, "下一笔新账户快照必须补报，不能永久漏报")
        self.assertIn("688708", self.pushes[0][1])
        self.assertIn("触发来源：fill_snapshot", self.pushes[0][1])

    def test_same_snapshot_is_idempotent(self):
        """同一账户快照每 2 秒重读也只告警一次；心跳时间不参与快照指纹。"""
        snap = self._snapshot(_REAL_MV / 0.85, "2026-12-04T10:00:00")
        self._write_heartbeat([snap])
        self.ns["_check_position_snapshot"]()
        self._write_heartbeat([snap, dict(snap, time="2026-12-04 10:01:00")])
        self.ns["_check_position_snapshot"]()
        self.ns["_check_position_snapshot"]()
        self.assertEqual(len(self.pushes), 1)

    def test_recovery_rearms_next_over_limit(self):
        """有效快照恢复至 80% 以下后，再次超限必须重新告警。"""
        high1 = self._snapshot(_REAL_MV / 0.85, "2026-12-04T10:00:00")
        low = self._snapshot(_REAL_MV / 0.70, "2026-12-04T10:01:00")
        high2 = self._snapshot(_REAL_MV / 0.95, "2026-12-04T10:02:00")
        for snap in (high1, low, high2):
            self._write_heartbeat([snap])
            self.ns["_check_position_snapshot"]()
        self.assertEqual(len(self.pushes), 2)
        self.assertIn("85.00%", self.pushes[0][1])
        self.assertIn("95.00%", self.pushes[1][1])

    def test_invalid_nav_and_failed_snapshot_never_alert(self):
        """缺 NAV、NaN/Inf/非正数/坏值及 account_snapshot_ok=False 全部静默。"""
        bad_navs = (None, 0, -1, float("nan"), float("inf"), "bad")
        for nav in bad_navs:
            with self.subTest(nav=nav):
                self._write_heartbeat([self._snapshot(nav, "2026-12-04T10:00:00")])
                self.ns["_check_position_snapshot"]()
                self.assertEqual(self.pushes, [])
        self._write_heartbeat([self._snapshot(
            _REAL_MV / 0.95, "2026-12-04T10:01:00", ok=False)])
        self.ns["_check_position_snapshot"]()
        self.assertEqual(self.pushes, [])

    def test_20261204_real_9506_percent_regression(self):
        """12-04：真实成本/NAV 峰值 95.06%，无 fill 也要报出完整真源口径。"""
        pos = {"SHSE.600000": {"qty": 1000, "cost": 95.06}}
        self._write_heartbeat([self._snapshot(
            100000.0, "2026-12-04T13:30:00", cash=4930.0, positions=pos)])
        self.ns["_check_position_snapshot"]()
        self.assertEqual(len(self.pushes), 1)
        msg = self.pushes[0][1]
        for token in ("95.06%", "账户NAV：100000.00 元", "可用现金：4930.00 元",
                      "成本估值：95060.00 元", "触发来源：snapshot", "持仓按成本估值"):
            self.assertIn(token, msg)

    def test_failed_push_has_bounded_retry(self):
        """发送失败允许重试，但同一高仓位状态最多尝试 3 次，不无限轰炸。"""
        attempts = []
        self.ns["_push"] = lambda *args: attempts.append(args) or False
        self.ns["_NAV_ALERT_RETRY_SEC"] = 0.0  # 离线去掉等待；生产仍为 30 秒退避
        self._write_heartbeat([self._snapshot(
            _REAL_MV / 0.90, "2026-12-04T10:00:00")])
        for _ in range(6):
            self.ns["_check_position_snapshot"]()
        self.assertEqual(len(attempts), 3)
        self.assertEqual(self.ns["_NAV_ALERT_STATE"]["attempts"], 3)


class TestPositionAlarmMainLoop(unittest.TestCase):
    def test_run_actually_checks_snapshot_before_sleep(self):
        """切出真实 run()，以 sleep 中断首轮：主循环必须实际调用快照检查。"""
        calls = []

        class _StopLoop(Exception):
            pass

        class _FakeTime:
            @staticmethod
            def sleep(_seconds):
                raise _StopLoop

        run_a = _SRC.index("def run(date_str: str = None):")
        run_b = _SRC.index("\ndef _write_self_heartbeat", run_a)
        with tempfile.TemporaryDirectory(prefix="watcher_loop_") as tmp:
            ns = {
                "os": os, "json": json, "datetime": datetime, "time": _FakeTime,
                "FEISHU_AVAILABLE": False,
                "_ensure_singleton": lambda: None,
                "_events_path": lambda day: os.path.join(tmp, "missing_%s.jsonl" % day),
                "_seen_signals": set(), "_last_push": {},
                "_NAV_ALERT_STATE": {"active": False, "attempts": 0,
                                      "next_retry_at": 0.0, "pending_fill": None},
                "_swallow": _diag_swallow,
                "handle_event": lambda rec: None,
                "_check_position_snapshot": lambda: calls.append("position_snapshot"),
                "_write_self_heartbeat": lambda: calls.append("self_heartbeat"),
                "_check_heartbeat": lambda: calls.append("heartbeat"),
            }
            ns["_roll_events_path"] = lambda day, fixed: (day, ns["_events_path"](day), False)
            exec(compile(_SRC[run_a:run_b], "watcher.py:run", "exec"), ns)
            with self.assertRaises(_StopLoop):
                ns["run"]("20261204")
        self.assertEqual(calls, ["position_snapshot", "self_heartbeat", "heartbeat"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
