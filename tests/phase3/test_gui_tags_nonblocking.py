# -*- coding: utf-8 -*-
"""技术标签批处理的**冷启动不阻塞**防回退单测（2026-10-04）。

背景：`Api.load_stock_tags_batch` 在**无缓存**时原来同步跑 40 线程 pandas+网络
（实测 23~35s），把 pywebview 主线程冻住——就是启动后第一次进建仓表/破位表时卡十几秒。
本次改为：冷启动也走后台线程算，立即返回空 tags；前端 10s 轮询，约 20s 后自填。

本测试把单票计算 `_stock_tags_one` 换成桩（离线、无网络），断言：
  T1 冷启动调用**立即**返回（< 慢桩耗时），且返回空 tags —— 证明未走同步计算。
  T2 冷启动确实**起了后台线程**（`_TAGS_RUNNING` 里多了一个批次键）。
  T3 后台算完后缓存被填充，标志复位；再次调用命中缓存拿到真值。
  T4 缓存**过期**时先返回旧值、不阻塞。

铁律：全离线。桩掉网络路径，不读 t_io/、不打网络。

运行：python tests/phase3/tesgui_tags_nonblocking.py
"""
import hashlib
import os
import socket
import ssl
import sys
import threading
import time
import traceback
import types
import unittest
import warnings
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

SLOW = 0.6  # 桩的“慢计算”耗时；冷调若走同步路径必 > 此值


class TestTagsColdNonBlocking(unittest.TestCase):
    """冷启动契约（全离线隔离）。

    2026-12-22：原夹具只桩了 `_stock_tags_one`，后台的 30min 预取、QuoteBus、
    MA5 日线读取、PE/PB 补全、结构层预热全部真实执行（会读 t_io、出网、首次
    import pandas），既污染其它用例，也掩盖了调用线程上的冷启动成本。
    这里把所有外部依赖替换为可计数桩，冷启动调度本身保持真实。
    """

    _MISSING = object()

    def setUp(self):
        # 全量回归与前序 GUI 用例共享 gui 模块。若直接替换 _TAGS_RUNNING，
        # 前序后台任务的 finally 会丢弃新集合里的键，而 tearDown 又恢复旧集合，
        # 已结束的任务因此被复活成永不清理的“运行中”键，并污染后续风向标用例。
        # 先让既有任务在原始函数/全局对象下完全收尾，再保存和替换状态。
        deadline = time.time() + 120.0
        while True:
            with gui._TAGS_LOCK:
                preexisting = set(gui._TAGS_RUNNING)
            if not preexisting:
                break
            if time.time() >= deadline:
                self.fail(f"前序标签后台任务未在 120s 内退出：{sorted(preexisting)}")
            time.sleep(0.01)

        self.api = gui.Api()
        self.codes = ["600000", "600001", "600002"]

        # 可调桩参数
        self.one_delay = SLOW
        self.one_fail_codes = set()
        self.prefetch_delay = 0.0
        self.quote_delay = 0.0

        # 计数器
        self._lock = threading.Lock()
        self.one_calls = []
        self.prefetch_calls = []
        self.quote_calls = []
        self.peek_calls = []
        self.ma5_calls = []
        self.kick_calls = []
        self.network_attempts = []
        self.provider_inits = []
        self._base_threads = set(threading.enumerate())

        # 保存全局状态与被替换函数
        self._saved_tags_cache = dict(gui._TAGS_CACHE)
        self._saved_one_cache = dict(gui._TAGS_ONE_CACHE)
        self._saved_running = gui._TAGS_RUNNING
        self._saved_pb_struct = dict(gui._PB_STRUCT_CACHE)
        self._saved_daily_sig = gui._tags_daily_sig
        self._orig_one = gui.Api._stock_tags_one
        self._orig_kick = gui.Api._kick_pb_struct_warm
        self._orig_ma5_descriptor = gui.Api.__dict__["_ma5_streak_info"]
        self._saved_adapter = sys.modules.get("analysis.trend30.adapter", self._MISSING)

        with gui._TAGS_LOCK:
            gui._TAGS_CACHE.clear()
            gui._TAGS_ONE_CACHE.clear()
        with gui._PB_STRUCT_LOCK:
            gui._PB_STRUCT_CACHE.clear()
        gui._TAGS_RUNNING = set()
        # 隔离真实日线：标签键的日线指纹使用合成值，不 stat/不读 t_io
        gui._tags_daily_sig = lambda code: (123456789, 1024)

        # 1) 单票标签：可配置慢/异常桩（完整签名，真正被后台调用）
        def _fake_one(_self, code, offline=False, date=None):
            with self._lock:
                self.one_calls.append((str(code), bool(offline), date))
            time.sleep(self.one_delay)
            if str(code) in self.one_fail_codes:
                raise RuntimeError("synthetic tag failure")
            return {"trend": "up", "box_pos": 0.5,
                    "tags": [{"label": f"t-{code}", "color": "g"}]}
        gui.Api._stock_tags_one = _fake_one

        # 2) 结构层预热：桩掉外部计算；读取仍走真实 _pb_struct_get（读内存缓存）
        def _fake_kick(_self, codes, force=False):
            with self._lock:
                self.kick_calls.append((list(codes), bool(force)))
        gui.Api._kick_pb_struct_warm = _fake_kick

        # 3) MA5：隔离真实日线 + QuoteBus 读取（默认 include_streak=True 路径照常执行）
        def _fake_ma5(cls, code, date=None):
            with self._lock:
                self.ma5_calls.append((str(code), date, threading.current_thread().name))
            return (3 if str(code).endswith("0") else 0, None, 0, 0)
        gui.Api._ma5_streak_info = classmethod(_fake_ma5)

        # 4) QuoteBus：get_quotes（PE/PB 补全）与 peek_quotes（实时价）都桩掉，可计数/可慢
        import core.market_data.quote_bus as qb
        self._qb = qb
        self._orig_get_quotes = qb.get_quotes
        self._orig_peek = qb.peek_quotes

        def _fake_get_quotes(codes, max_age_sec=8.0):
            with self._lock:
                self.quote_calls.append(list(codes))
            time.sleep(self.quote_delay)
            return {str(c): {"pe": 12.5, "pb": 1.25} for c in codes}

        def _fake_peek(codes, max_age_sec=None):
            with self._lock:
                self.peek_calls.append(list(codes))
            return {}
        qb.get_quotes = _fake_get_quotes
        qb.peek_quotes = _fake_peek

        # 5) 30min 预取：注入轻量假模块，避免 import adapter 时把 pandas/numpy 预热掉
        #    （那会掩盖冷进程里调用线程首次 import 的真实成本）。
        fake_adapter = types.ModuleType("analysis.trend30.adapter")

        def _fake_prefetch(codes, workers=8):
            with self._lock:
                self.prefetch_calls.append((list(codes), int(workers)))
            time.sleep(self.prefetch_delay)
            return 0
        fake_adapter.prefetch_30min = _fake_prefetch
        sys.modules["analysis.trend30.adapter"] = fake_adapter

        # 6) 离线保证：拦截真实 SSL / socket 连接，并记录真实行情提供方初始化
        self._orig_sock_connect = socket.socket.connect
        self._orig_ssl_connect = ssl.SSLSocket.connect

        def _make_block_connect(orig_connect):
            def _block_connect(sock, addr, *a, **kw):
                cur = threading.current_thread()
                # 只拦截本用例调用线程及本用例新起的后台线程；全量回归中其它
                # 用例遗留的后台线程不在本用例离线保证范围内，原样放行。
                if cur is not threading.main_thread() and cur in self._base_threads:
                    return orig_connect(sock, addr, *a, **kw)
                with self._lock:
                    self.network_attempts.append((
                        type(sock).__name__, repr(addr), cur.name,
                        [(f.filename, f.lineno, f.name)
                         for f in traceback.extract_stack()[-8:]]))
                raise AssertionError(f"测试禁止真实网络连接：{addr}")
            return _block_connect

        socket.socket.connect = _make_block_connect(self._orig_sock_connect)
        ssl.SSLSocket.connect = _make_block_connect(self._orig_ssl_connect)

        self._tp_absent = "core.market_data.tencent_provider" not in sys.modules
        if not self._tp_absent:
            tp = sys.modules["core.market_data.tencent_provider"]
            self._orig_tp_init = tp.TencentProvider.__init__

            def _block_tp_init(inst, *a, **kw):
                cur = threading.current_thread()
                if cur is not threading.main_thread() and cur in self._base_threads:
                    return self._orig_tp_init(inst, *a, **kw)
                with self._lock:
                    self.provider_inits.append((a, kw))
                raise AssertionError("测试禁止真实行情提供方初始化")

            tp.TencentProvider.__init__ = _block_tp_init

        self._warnings_ctx = warnings.catch_warnings(record=True)
        self._warnings = self._warnings_ctx.__enter__()
        warnings.simplefilter("always", ResourceWarning)

    def _wait_bg(self, timeout=10.0):
        """等后台标签线程及其工作线程全部结束，再允许恢复桩/全局缓存。"""
        t0 = time.time()
        while gui._TAGS_RUNNING and time.time() - t0 < timeout:
            time.sleep(0.01)
        deadline = time.time() + 3.0
        for t in list(threading.enumerate()):
            if t in self._base_threads or t is threading.current_thread():
                continue
            if t.is_alive():
                t.join(timeout=max(0.0, deadline - time.time()))
        self.assertEqual(gui._TAGS_RUNNING, set(), "后台标签任务未在超时内结束")

    def tearDown(self):
        try:
            self._wait_bg()
            self.assertEqual(self.network_attempts, [],
                             f"测试运行出现真实网络连接：{self.network_attempts}")  # noqa: E501
            self.assertEqual(self.provider_inits, [],
                             "测试运行初始化了真实行情提供方")
            if self._tp_absent:
                self.assertNotIn("core.market_data.tencent_provider", sys.modules,
                                 "测试运行加载了真实行情提供方模块")
            ssl_warns = [w for w in self._warnings
                         if issubclass(w.category, ResourceWarning)
                         and ("ssl" in str(w.message).lower()
                              or "socket" in str(w.message).lower())]
            self.assertEqual(ssl_warns, [],
                             f"测试运行出现 SSL/socket ResourceWarning：{[str(w.message) for w in ssl_warns]}")
        finally:
            # 恢复被替换函数/模块
            gui.Api._stock_tags_one = self._orig_one
            gui.Api._kick_pb_struct_warm = self._orig_kick
            gui.Api._ma5_streak_info = self._orig_ma5_descriptor
            gui._tags_daily_sig = self._saved_daily_sig
            self._qb.get_quotes = self._orig_get_quotes
            self._qb.peek_quotes = self._orig_peek
            if self._saved_adapter is self._MISSING:
                sys.modules.pop("analysis.trend30.adapter", None)
            else:
                sys.modules["analysis.trend30.adapter"] = self._saved_adapter
            socket.socket.connect = self._orig_sock_connect
            ssl.SSLSocket.connect = self._orig_ssl_connect
            if not self._tp_absent:
                tp = sys.modules["core.market_data.tencent_provider"]
                tp.TencentProvider.__init__ = self._orig_tp_init
            # 恢复全局缓存/集合/运行集合（全部后台已 join）
            with gui._TAGS_LOCK:
                gui._TAGS_CACHE.clear()
                gui._TAGS_CACHE.update(self._saved_tags_cache)
                gui._TAGS_ONE_CACHE.clear()
                gui._TAGS_ONE_CACHE.update(self._saved_one_cache)
            with gui._PB_STRUCT_LOCK:
                gui._PB_STRUCT_CACHE.clear()
                gui._PB_STRUCT_CACHE.update(self._saved_pb_struct)
            gui._TAGS_RUNNING = self._saved_running
            self._warnings_ctx.__exit__(None, None, None)

    def _key(self):
        """与 `load_stock_tags_batch` 的 `_cache_key` 同形：`{today}:{_dkey}:{codes_fp}`。

        2026-10-23 键里加了 `_dkey`（历史日回看），这里少写一段 ⇒ 永远取不到缓存
        （既有失败，2026-10-29 修）。
        """
        today = datetime.now().strftime("%Y-%m-%d")
        fp = hashlib.md5(",".join(sorted(set(self.codes))).encode()).hexdigest()[:12]
        return f"{today}::{fp}"

    def test_01_冷启动立即返回空且不起同步计算(self):
        t = time.perf_counter()
        r = self.api.load_stock_tags_batch(self.codes)
        dt = time.perf_counter() - t
        self.assertLess(dt, SLOW, f"冷启动阻塞了 {dt:.2f}s，疑似走了同步计算路径")
        self.assertEqual(r.get("tags"), {}, "冷启动应先返回空 tags（数据由后台填）")

    def test_02_冷启动起了后台线程(self):
        self.api.load_stock_tags_batch(self.codes)
        self.assertTrue(gui._TAGS_RUNNING, "冷启动未起后台线算（_TAGS_RUNNING 未置位）")
        self.assertEqual(len(gui._TAGS_RUNNING), 1, "同一批只应有一个后台单飞键")

    def test_03_后台算完填充缓存并复位(self):
        self.api.load_stock_tags_batch(self.codes)
        self._wait_bg()
        self.assertFalse(gui._TAGS_RUNNING, "后台算完但标志未复位")
        with gui._TAGS_LOCK:
            c = gui._TAGS_CACHE.get(self._key())
        self.assertIsNotNone(c, "后台算完未写入缓存")
        self.assertEqual(len(c["tags"]), len(self.codes))
        self.assertEqual(len(self.one_calls), len(self.codes), "同批不应重复单票计算")
        self.assertEqual(len(self.prefetch_calls), 1, "30min 预取应被调用一次")
        self.assertEqual(len(self.quote_calls), 1, "QuoteBus PE/PB 应补全一次")
        # 再次调用：命中缓存，拿到真值且秒回
        t = time.perf_counter()
        r = self.api.load_stock_tags_batch(self.codes)
        self.assertLess(time.perf_counter() - t, SLOW, "缓存命中却仍在阻塞")
        self.assertEqual(len(r.get("tags", {})), len(self.codes))
        labels = [tg["label"] for tg in r["tags"]["600000"]["tags"]]
        self.assertIn("PE 12.5", labels)
        self.assertIn("PB 1.25", labels)
        self.assertEqual(sum(1 for x in labels if x.startswith("PE ")), 1)
        self.assertEqual(sum(1 for x in labels if x.startswith("PB ")), 1)

    def test_04_过期缓存先返回旧值不阻塞(self):
        # 预置一份“过期”缓存
        with gui._TAGS_LOCK:
            gui._TAGS_CACHE[self._key()] = {
                "ts": time.time() - (gui._tags_ttl_now() + 5),
                "tags": {"600000": {"trend": "flat", "tags": []}},
            }
        t = time.perf_counter()
        r = self.api.load_stock_tags_batch(self.codes)
        self.assertLess(time.perf_counter() - t, SLOW, "过期缓存分支阻塞了")
        self.assertIn("600000", r.get("tags", {}), "过期时应先返回旧值")
        self._wait_bg()
        self.assertEqual(len(self.prefetch_calls), 1, "过期缓存后台应重算")
        with gui._TAGS_LOCK:
            c = gui._TAGS_CACHE.get(self._key())
        self.assertEqual(len(c["tags"]), len(self.codes), "后台重算应刷新整批缓存")

    def test_05_同批重复请求单飞(self):
        self.one_delay = 0.2
        self.api.load_stock_tags_batch(self.codes)
        self.api.load_stock_tags_batch(self.codes)
        self.assertEqual(len(gui._TAGS_RUNNING), 1, "同批重复请求不应再起第二条后台")
        self._wait_bg()
        self.assertEqual(len(self.one_calls), len(self.codes), "单飞失败：单票被重复计算")
        self.assertEqual(len(self.prefetch_calls), 1, "单飞失败：预取被重复触发")

    def test_06_后台异常后running复位(self):
        self.one_delay = 0.02
        self.one_fail_codes = {"600001"}
        self.api.load_stock_tags_batch(self.codes)
        self._wait_bg()
        self.assertFalse(gui._TAGS_RUNNING, "后台异常后 _TAGS_RUNNING 未复位")
        with gui._TAGS_LOCK:
            c = gui._TAGS_CACHE.get(self._key())
        self.assertIsNotNone(c, "单票异常不应导致整批缓存丢失")
        self.assertEqual(len(c["tags"]), len(self.codes))

    def test_07_慢预取慢QuoteBus不阻塞首拍且默认include_streak(self):
        self.one_delay = 0.02
        self.prefetch_delay = 0.8
        self.quote_delay = 0.8
        main_thread = threading.current_thread().name
        t = time.perf_counter()
        # 默认 include_streak=True，真实走 _with_struct → _ma5_streak_info 组装
        r = self.api.load_stock_tags_batch(self.codes)
        dt = time.perf_counter() - t
        self.assertLess(dt, SLOW, f"慢后台阻塞首拍 {dt:.2f}s")
        self.assertEqual(r.get("tags"), {}, "首拍应先返回空 tags")
        self.assertEqual(len(self.ma5_calls), len(self.codes), "include_streak 默认应被组装")
        self.assertTrue(all(tn == main_thread for _, _, tn in self.ma5_calls),
                        "MA5 组装应在调用线程完成，不应串到后台线程")
        # 首拍返回时后台预取可能仍在慢执行
        self.assertLessEqual(len(self.prefetch_calls), 1)
        self._wait_bg(timeout=10)
        self.assertEqual(len(self.prefetch_calls), 1, "慢预取后台应完成一次")
        self.assertEqual(len(self.quote_calls), 1, "慢 QuoteBus 后台应完成一次")
        with gui._TAGS_LOCK:
            c = gui._TAGS_CACHE.get(self._key())
        self.assertIsNotNone(c, "慢后台完成后应填充缓存")
        self.assertEqual(len(c["tags"]), len(self.codes))
        # 轮询（命中缓存）能取得真实标签 + 唯一 PE/PB
        r2 = self.api.load_stock_tags_batch(self.codes)
        labels = [tg["label"] for tg in r2["tags"]["600000"]["tags"]]
        self.assertIn("t-600000", labels)
        self.assertEqual(sum(1 for x in labels if x.startswith("PE ")), 1)
        self.assertEqual(sum(1 for x in labels if x.startswith("PB ")), 1)

    def test_08_离线保证不触网不初始化真实提供方(self):
        self.one_delay = 0.02
        self.api.load_stock_tags_batch(self.codes)
        self._wait_bg()
        self.assertEqual(self.network_attempts, [])
        self.assertEqual(self.provider_inits, [])
        self.assertTrue(self.prefetch_calls)
        self.assertTrue(self.quote_calls)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestTagsInvalidateOnDailyCacheChange(unittest.TestCase):
    """2026-10-29 owner：「688102 明明站上 5 日线，技术标签却写破 5 日线」。

    根因：标签**完全由日线缓存算出来**，而逐只缓存只按 `(代码, offline, 日期)` + TTL 记
    ⇒ 缓存后来合并进了新的 bar，旧标签仍被 TTL 钉住（盘后 6 小时）⇒ 整晚都是错的。
    修法：key 里带上**日线缓存指纹**（mtime_ns, size）。本类钉住它。
    """

    def setUp(self):
        self._orig = gui._tags_daily_sig
        self._saved = dict(gui._TAGS_ONE_CACHE)
        with gui._TAGS_LOCK:
            gui._TAGS_ONE_CACHE.clear()

    def tearDown(self):
        gui._tags_daily_sig = self._orig
        with gui._TAGS_LOCK:
            gui._TAGS_ONE_CACHE.clear()
            gui._TAGS_ONE_CACHE.update(self._saved)

    def test_指纹变了key就变(self):
        gui._tags_daily_sig = lambda code: (111, 222)
        k1 = gui._tags_key("688102", False, None)
        gui._tags_daily_sig = lambda code: (333, 444)
        k2 = gui._tags_key("688102", False, None)
        self.assertNotEqual(k1, k2, "日线缓存变了，标签键必须跟着变")

    def test_缓存更新后不再命中旧标签(self):
        gui._tags_daily_sig = lambda code: (111, 222)
        with gui._TAGS_LOCK:
            gui._TAGS_ONE_CACHE[gui._tags_key("688102", False, None)] = (
                time.time(), {"tags": [{"label": "破5日线"}], "bias5": -5.02})
        self.assertEqual(len(gui.Api._tags_partial(["688102"], False)), 1)
        # 日线缓存补进了新 bar（mtime/size 变化）⇒ 旧标签必须**不再被交付**
        gui._tags_daily_sig = lambda code: (999, 999)
        self.assertEqual(gui.Api._tags_partial(["688102"], False), {},
                         "缓存更新后还返回旧标签 ⇒ 就是 688102 那类'整晚显示破位'")

    def test_指纹取不到时不影响可用性(self):
        gui._tags_daily_sig = lambda code: None       # 文件不存在/权限问题
        self.assertIsNotNone(gui._tags_key("999999", False, None))
