# -*- coding: utf-8 -*-
"""PUSH-19006 通知可靠性离线回归（2026-12-04）。

覆盖 19006 有界重试/死信、普通网络耗尽死信、19024 永久错误、fill 跨重启幂等、
死信补投审计与坏行保留、watcher 后台低频有界且不递归的自动入口。
所有 HTTP 均 mock；所有文件均位于 TemporaryDirectory；绝不启动常驻 watcher。
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_GM_BRIDGE = os.path.join(_ROOT, "execution", "auto", "_gm", "gm_bridge")
for _p in (_ROOT, _GM_BRIDGE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import feishu  # noqa: E402
import watcher  # noqa: E402


class _FakeResp:
    def __init__(self, body):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _read_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [ln for ln in f.read().splitlines() if ln.strip()]


def _read_jsonl(path):
    return [json.loads(ln) for ln in _read_lines(path)]


class _FeishuTempBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="push_19006_")
        self.dl_path = os.path.join(self._tmp.name, "deadletter.jsonl")
        self.delivery_path = os.path.join(self._tmp.name, "delivered.jsonl")
        self.audit_path = os.path.join(self._tmp.name, "resend_audit.jsonl")
        self._patchers = [
            mock.patch("feishu._deadletter_path", return_value=self.dl_path),
            mock.patch("feishu._delivery_log_path", return_value=self.delivery_path),
            mock.patch("feishu._resend_audit_path", return_value=self.audit_path),
        ]
        for p in self._patchers:
            p.start()
        self._sleep_p = mock.patch("feishu.time.sleep")
        self.sleep = self._sleep_p.start()
        self._old_hook = feishu._WEBHOOK_CACHE
        feishu._WEBHOOK_CACHE = "https://open.feishu.cn/open-apis/bot/v2/hook/offline"

    def tearDown(self):
        self._sleep_p.stop()
        for p in self._patchers:
            p.stop()
        feishu._WEBHOOK_CACHE = self._old_hook
        self._tmp.cleanup()

    @staticmethod
    def payload(text="掘金模拟盘 离线测试"):
        return {"msg_type": "text", "content": {"text": text}}


class TestTransientServiceAndDeadletter(_FeishuTempBase):
    def test_19006_retry_then_success_uses_bounded_backoff(self):
        internal = _FakeResp({"code": 19006, "data": {}, "msg": "internal error"})
        with mock.patch("feishu.urllib.request.urlopen",
                        side_effect=[internal, _FakeResp({"code": 0})]) as post:
            sent, err = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-19006-success")
        self.assertTrue(sent)
        self.assertEqual(err, "")
        self.assertEqual(post.call_count, 2)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [2])
        self.assertEqual(_read_lines(self.dl_path), [])
        self.assertTrue(feishu.was_message_delivered("fill-19006-success"))

    def test_19006_exhaustion_writes_one_deduped_deadletter(self):
        internal = _FakeResp({"code": 19006, "data": {}, "msg": "internal error"})
        with mock.patch("feishu.urllib.request.urlopen", return_value=internal) as post:
            sent1, err1 = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-19006-stuck")
            sent2, err2 = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-19006-stuck")
        self.assertFalse(sent1)
        self.assertFalse(sent2)
        self.assertIn("19006", err1)
        self.assertIn("死信队列", err2)
        self.assertEqual(post.call_count, 3, "第二次同 ID 调用由死信队列接管，不重新轰炸 webhook")
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [2, 4])
        records = _read_jsonl(self.dl_path)
        self.assertEqual(len(records), 1, "同 fill 重试/重读不得落多条死信")
        self.assertEqual(records[0]["message_id"], "fill-19006-stuck")
        self.assertEqual(records[0]["attempts"], 3)

    def test_network_exhaustion_also_writes_deadletter(self):
        with mock.patch("feishu.urllib.request.urlopen",
                        side_effect=TimeoutError("offline timeout")) as post:
            sent, err = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-network-stuck")
        self.assertFalse(sent)
        self.assertIn("TimeoutError", err)
        self.assertEqual(post.call_count, 3)
        records = _read_jsonl(self.dl_path)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["message_id"], "fill-network-stuck")

    def test_parse_exhaustion_also_writes_deadletter(self):
        with mock.patch("feishu.urllib.request.urlopen",
                        return_value=_FakeResp(b"not-json")) as post:
            sent, err = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-parse-stuck")
        self.assertFalse(sent)
        self.assertIn("JSONDecodeError", err)
        self.assertEqual(post.call_count, 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [2, 4])
        self.assertEqual(_read_jsonl(self.dl_path)[0]["message_id"], "fill-parse-stuck")

    def test_19024_is_permanent_and_never_retried_or_deadlettered(self):
        body = _FakeResp({"code": 19024, "msg": "Key Words Not Found"})
        with mock.patch("feishu.urllib.request.urlopen", return_value=body) as post:
            sent, err = feishu.send_feishu_payload_ex(
                self.payload(), message_id="fill-bad-keyword")
        self.assertFalse(sent)
        self.assertIn("19024", err)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.sleep.call_count, 0)
        self.assertEqual(_read_lines(self.dl_path), [])


class TestDeadletterResend(_FeishuTempBase):
    def _entry(self, i):
        return {
            "event": "feishu_deadletter", "time": f"2026-12-04 10:00:0{i}",
            "channel": "auto", "message_id": f"fill-resend-{i}",
            "error": "飞书返回异常: {'code': 19006}", "attempts": 3,
            "resend_attempts": 0, "title": f"成交{i}",
            "payload": self.payload(f"掘金模拟盘 补投{i}"),
        }

    def _seed(self, entries, prefix_lines=None):
        os.makedirs(os.path.dirname(self.dl_path), exist_ok=True)
        raw = list(prefix_lines or [])
        raw += [json.dumps(e, ensure_ascii=False) for e in entries]
        with open(self.dl_path, "w", encoding="utf-8") as f:
            for ln in raw:
                f.write(ln + "\n")
        return raw

    def test_empty_deadletter_is_a_true_noop(self):
        self._seed([])
        os.utime(self.dl_path, ns=(1_000_000_000, 1_000_000_000))
        before = os.stat(self.dl_path).st_mtime_ns
        with mock.patch("feishu.get_webhook",
                        side_effect=AssertionError("空死信不应读取 webhook")):
            report = feishu.resend_deadletters(limit=2)
        self.assertEqual((report["total"], report["resent"], report["kept"]),
                         (0, 0, 0))
        self.assertEqual(report["results"], [])
        self.assertEqual(os.stat(self.dl_path).st_mtime_ns, before,
                         "空文件补投不得做原子重写或刷新 mtime")

    def test_resend_success_removes_and_persists_receipt_and_audit(self):
        self._seed([self._entry(1)])
        with mock.patch("feishu.urllib.request.urlopen",
                        return_value=_FakeResp({"code": 0})) as post:
            report = feishu.resend_deadletters(limit=2)
        self.assertEqual((report["total"], report["resent"], report["kept"]), (1, 1, 0))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(_read_lines(self.dl_path), [])
        self.assertTrue(feishu.was_message_delivered("fill-resend-1"))
        audits = _read_jsonl(self.audit_path)
        self.assertEqual(len(audits), 1)
        self.assertTrue(audits[0]["sent"])
        self.assertEqual(audits[0]["message_id"], "fill-resend-1")

    def test_resend_failure_keeps_counts_and_writes_failure_audit(self):
        self._seed([self._entry(1)])
        with mock.patch("feishu.urllib.request.urlopen",
                        side_effect=TimeoutError("still offline")):
            report = feishu.resend_deadletters(limit=2)
        self.assertEqual((report["resent"], report["kept"]), (0, 1))
        record = _read_jsonl(self.dl_path)[0]
        self.assertEqual(record["resend_attempts"], 1)
        self.assertIn("TimeoutError", record["last_resend_error"])
        audits = _read_jsonl(self.audit_path)
        self.assertEqual(len(audits), 1)
        self.assertFalse(audits[0]["sent"])
        self.assertIn("TimeoutError", audits[0]["error"])

    def test_bad_and_unprocessed_lines_survive_atomic_bounded_rewrite(self):
        raw = self._seed([self._entry(1), self._entry(2), self._entry(3)],
                         prefix_lines=["这不是JSON"])
        with mock.patch("feishu.urllib.request.urlopen",
                        return_value=_FakeResp({"code": 0})) as post:
            report = feishu.resend_deadletters(limit=2)
        self.assertEqual(post.call_count, 2, "每批两条，不能扫描后无界重投")
        self.assertEqual((report["total"], report["resent"], report["kept"]), (2, 2, 2))
        lines = _read_lines(self.dl_path)
        self.assertEqual(lines, [raw[0], raw[3]], "坏行与未处理行必须逐字保留")
        self.assertFalse(feishu.was_message_delivered("fill-resend-3"))

    def test_existing_delivery_receipt_skips_webhook_and_cleans_deadletter(self):
        self._seed([self._entry(1)])
        feishu._record_delivery("fill-resend-1", "test")
        with mock.patch("feishu.urllib.request.urlopen") as post:
            report = feishu.resend_deadletters(limit=1)
        self.assertEqual(post.call_count, 0)
        self.assertEqual(report["resent"], 1)
        self.assertTrue(report["results"][0]["already_sent"])
        self.assertEqual(_read_lines(self.dl_path), [])


class TestFillRestartIdempotency(_FeishuTempBase):
    def setUp(self):
        super().setUp()
        self.bridge_dir = os.path.join(self._tmp.name, "bridge")
        os.makedirs(self.bridge_dir, exist_ok=True)
        self._watcher_patchers = [
            mock.patch.object(watcher, "BRIDGE_DIR", self.bridge_dir),
            mock.patch.object(watcher, "FEISHU_AVAILABLE", True),
            mock.patch.object(watcher, "_stock_label", lambda code: code),
            mock.patch.object(watcher, "_track_position", lambda rec: None),
        ]
        for p in self._watcher_patchers:
            p.start()
        watcher._seen_signals.clear()
        watcher._last_push.clear()

    def tearDown(self):
        for p in self._watcher_patchers:
            p.stop()
        watcher._seen_signals.clear()
        watcher._last_push.clear()
        super().tearDown()

    @staticmethod
    def fill():
        return {"event": "fill", "time": "2026-12-03 10:00:02.737857",
                "code": "605198", "side": "BUY", "qty": 700,
                "price": 47.13999938964844,
                "order_id": "3f968b70-eebd-11f1-b6e4-00163e022aa6",
                "pos_after": 700}

    def _restart_memory(self):
        # 清空全部进程内防重状态，等价于新进程；磁盘回执/死信不动。
        watcher._seen_signals.clear()
        watcher._last_push.clear()

    def _pushes(self):
        records = []
        for name in os.listdir(self.bridge_dir):
            if name.startswith("pushes_"):
                records.extend(_read_jsonl(os.path.join(self.bridge_dir, name)))
        return records

    def test_successful_fill_is_not_resent_after_restart_replay(self):
        rec = self.fill()
        self.assertEqual(watcher._fill_message_id(rec), watcher._fill_message_id(dict(rec)))
        with mock.patch("feishu.urllib.request.urlopen",
                        return_value=_FakeResp({"code": 0})) as post:
            watcher.handle_event(rec)
            self._restart_memory()
            watcher.handle_event(dict(rec))
        self.assertEqual(post.call_count, 1, "持久送达回执必须挡住重启后的重复推送")
        pushes = self._pushes()
        self.assertEqual(len(pushes), 1)
        self.assertTrue(pushes[0]["sent"])
        self.assertEqual(pushes[0]["message_id"], watcher._fill_message_id(rec))

    def test_failed_fill_replay_dedups_deadletter_then_resend_success_blocks_replay(self):
        rec = self.fill()
        internal = _FakeResp({"code": 19006, "data": {}, "msg": "internal error"})
        with mock.patch("feishu.urllib.request.urlopen", return_value=internal) as post:
            watcher.handle_event(rec)
            self._restart_memory()
            watcher.handle_event(dict(rec))
        self.assertEqual(post.call_count, 3, "重启重读待死信 fill 不再另起三次发送")
        self.assertEqual(len(_read_jsonl(self.dl_path)), 1)
        pushes = self._pushes()
        self.assertEqual(len(pushes), 1)
        self.assertFalse(pushes[0]["sent"])
        self.assertIn("message_id", pushes[0])

        with mock.patch("feishu.urllib.request.urlopen",
                        return_value=_FakeResp({"code": 0})) as resend_post:
            report = feishu.resend_deadletters(limit=1)
            self.assertEqual(report["resent"], 1)
            self._restart_memory()
            watcher.handle_event(dict(rec))
        self.assertEqual(resend_post.call_count, 1, "补投成功后重放不得再次请求 webhook")
        self.assertEqual(_read_lines(self.dl_path), [])
        self.assertTrue(feishu.was_message_delivered(watcher._fill_message_id(rec)))


class TestFillPositionNotificationTruth(unittest.TestCase):
    """Stage29：通知不得把缺失/本地推导的持仓冒充 GM 账户真源。"""

    def test_local_derived_position_is_explicitly_labelled(self):
        rec = {"pos_after": 900, "pos_after_source": "local_derived"}
        text = watcher._fill_position_text(rec)
        self.assertIn("本地成交后持仓", text)
        self.assertIn("900股", text)
        self.assertIn("heartbeat", text)

    def test_unknown_position_waits_for_heartbeat_not_zero_or_none(self):
        for rec in ({"pos_after": None, "pos_after_source": "baseline_unknown"},
                    {"pos_after": None}, {}):
            with self.subTest(rec=rec):
                text = watcher._fill_position_text(rec)
                self.assertIn("待 heartbeat 确认", text)
                self.assertNotIn("None股", text)
                self.assertNotIn("0股", text)

    def test_legacy_numeric_position_is_not_promoted_to_gm_truth(self):
        text = watcher._fill_position_text({"pos_after": 700})
        self.assertIn("本地", text)
        self.assertIn("700股", text)
        self.assertIn("heartbeat", text)

    def test_gm_absolute_and_nonfinite_values_have_distinct_truth_labels(self):
        gm = watcher._fill_position_text({"pos_after": 900,
                                          "pos_after_source": "gm_absolute"})
        self.assertIn("GM账户口径", gm)
        self.assertIn("900股", gm)
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                text = watcher._fill_position_text({"pos_after": value,
                                                    "pos_after_source": "gm_absolute"})
                self.assertIn("待 heartbeat 确认", text)
                self.assertNotIn("GM账户口径", text)


class TestWatcherAutomaticResend(unittest.TestCase):
    def setUp(self):
        self._reset_state()

    def tearDown(self):
        worker = watcher._DEADLETTER_RESEND_STATE.get("thread")
        if worker is not None and worker.is_alive():
            worker.join(timeout=2)
        self._reset_state()

    @staticmethod
    def _reset_state():
        with watcher._DEADLETTER_RESEND_LOCK:
            watcher._DEADLETTER_RESEND_STATE.update(running=False, next_at=0.0, thread=None)

    def test_auto_entry_is_background_bounded_singleflight_and_nonrecursive(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def fake_resend(limit):
            calls.append(limit)
            entered.set()
            if not release.wait(timeout=2):
                raise TimeoutError("test release timeout")
            return {"results": [{"message_id": "fill-auto-1", "title": "成交",
                                 "sent": True, "error": "", "already_sent": False}]}

        try:
            with mock.patch.object(watcher, "FEISHU_AVAILABLE", True), \
                 mock.patch.object(watcher, "_resend_deadletters", side_effect=fake_resend), \
                 mock.patch.object(watcher, "_push") as normal_push, \
                 mock.patch.object(watcher, "_log_push") as audit:
                self.assertTrue(watcher._maybe_resend_deadletters(now=1000.0))
                self.assertTrue(entered.wait(timeout=1), "后台补投线程未启动")
                # fake_resend 仍阻塞时调度函数已经返回，证明主链不等待网络。
                self.assertFalse(watcher._maybe_resend_deadletters(now=1001.0))
                self.assertEqual(calls, [watcher._DEADLETTER_RESEND_BATCH_SIZE])
                release.set()
                worker = watcher._DEADLETTER_RESEND_STATE["thread"]
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
                self.assertFalse(watcher._DEADLETTER_RESEND_STATE["running"])
                normal_push.assert_not_called()
                audit.assert_called_once()
                self.assertEqual(audit.call_args.kwargs["message_id"], "fill-auto-1")
                self.assertEqual(audit.call_args.kwargs["action"], "deadletter_resend")
                self.assertFalse(watcher._maybe_resend_deadletters(
                    now=1000.0 + watcher._DEADLETTER_RESEND_INTERVAL_SEC - 1))
        finally:
            release.set()
            worker = watcher._DEADLETTER_RESEND_STATE.get("thread")
            if worker is not None:
                worker.join(timeout=2)

    def test_normal_main_loop_actually_invokes_auto_entry_once(self):
        class StopLoop(Exception):
            pass

        with tempfile.TemporaryDirectory(prefix="watcher_auto_entry_") as td, \
             mock.patch.object(watcher, "_ensure_singleton"), \
             mock.patch.object(watcher, "FEISHU_AVAILABLE", False), \
             mock.patch.object(watcher, "_events_path", return_value=os.path.join(td, "missing.jsonl")), \
             mock.patch.object(watcher, "_roll_events_path",
                               side_effect=lambda day, fixed: (day, os.path.join(td, "missing.jsonl"), False)), \
             mock.patch.object(watcher, "_maybe_resend_deadletters") as auto, \
             mock.patch.object(watcher, "_check_position_snapshot"), \
             mock.patch.object(watcher, "_write_self_heartbeat"), \
             mock.patch.object(watcher, "_check_heartbeat"), \
             mock.patch.object(watcher.time, "sleep", side_effect=StopLoop):
            with self.assertRaises(StopLoop):
                watcher.run()
        auto.assert_called_once_with()


if __name__ == "__main__":
    unittest.main(verbosity=2)
