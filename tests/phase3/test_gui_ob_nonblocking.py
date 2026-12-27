# -*- coding: utf-8 -*-
"""持仓体检 `load_ob_analysis` 的**冷启动不阻塞**防回退单测（2026-10-04，2026-10-10 改口径）。

背景：`load_ob_analysis` 逐只算 KDJ/CCI/标签/30min 判定（纯 Python 重活）⇒ 图表预热后同步跑
实测 **9~11s** 冻 pywebview 主线程。2026-10-10 改 **SWR**：`load_ob_analysis` 只读缓存/起后台算，
冷启动立即返回 `pending` 占位（前端重拉补）；计算体抽到 `_load_ob_analysis_impl`。

断言：
  T1 冷启动（无缓存）**立即**返回 `pending` 占位 —— 证明未同步算。
  T2 图表缓存就绪后，`_load_ob_analysis_impl` 读缓存出结果、不再 `pending`（wrapper 仍非阻塞）。
  T3 已清仓(qty=0)不计入 `pending`。

铁律：全离线。补桩 `_load_json` 提供固定持仓，不读真实 holdings 文件、不打网络。

运行：python tests/phase3/tesgui_ob_nonblocking.py
"""
import os
import sys
import time
import unittest
from datetime import datetime
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import pandas  # noqa: E402,F401  预导入：真机由 load_day 早已载入，避免把首次 import 计进断言
import numpy  # noqa: E402,F401
import gui  # noqa: E402


def _fake_chart(n=40, close=10.0):
    """最小可用图表 payload（够 load_ob_analysis 跑完：ohlc/volume/rsi/macd/boll/channel）。"""
    ohlc = [[close, close, close - 0.1, close + 0.1] for _ in range(n)]  # [open, close, low, high]
    return {
        "available": True,
        "period_data": {"daily": {
            "ohlc": ohlc,
            "volume": [1000.0] * n,
            "rsi": [50.0] * n,
            "macd": {"dif": [0.0] * n},
            "boll": {"up": [close + 1.0] * n},
        }},
        "channel": {"direction": "flat"},
    }


def _empty_df():
    return pandas.DataFrame()


class TestObNonBlocking(unittest.TestCase):
    def setUp(self):
        import tempfile
        import threading
        from pathlib import Path
        self._threads_before = {t.ident for t in threading.enumerate()}
        self.api = gui.Api()
        self._orig_load_json = gui._load_json
        # 2026-10-09：OB 现读 30min 磁盘缓存（`_m30_bars_cache_only` → `_fetch_min_bars_disk`）。
        # 测试桩成空 → 30min 列整体缺席、趋势回退日线；保证**全离线**且不依赖真实 cache。
        self._orig_min_disk = gui._fetch_min_bars_disk
        gui._fetch_min_bars_disk = lambda ts_code, freq: _empty_df()
        self._holdings = {
            "000001_A": {"name": "甲", "qty": 100},
            "600000_B": {"name": "乙", "qty": 200},
            "300000_C": {"name": "丙", "qty": 0},   # 已清仓：不计
        }
        gui._load_json = lambda p, d=None: (
            self._holdings if str(p) == str(gui.HOLDINGS_MANUAL)
            else (d if d is not None else {}))
        self._saved_cache = dict(getattr(self.api, "_stock_chart_cache", {}))
        self.api._stock_chart_cache = {}
        self._saved_m30 = dict(gui._M30_SNAP_CACHE)
        gui._M30_SNAP_CACHE.clear()
        self._today = datetime.now().strftime("%Y-%m-%d")

        # 2026-12-27 回归环境隔离：`load_ob_analysis` 起的后台 `ob-analysis/ob-scan/tags`
        # 线程会经 `_pool_rows_compute → load_stock_tags_batch → _stock_tags_one(offline=True)`
        # 写生产 stock_tags，并经 `_stock_tags_from_df → get_trend30` 写 trend30_slot；
        # 旧 tearDown 未等后台线程结束就恢复全局状态，导致线程存活到后续用例（甚至触网）。
        # 本夹具重定向两根缓存目录到独立临时沙箱、离线化外部取数、保存/恢复全部状态，
        # 且 tearDown 先等线程退出再恢复。
        env_root = os.environ.get("REGRESSION_ISOLATION_SANDBOX")
        if env_root:
            self._iso_tmp = None
            iso = Path(env_root)
        else:
            self._iso_tmp = tempfile.TemporaryDirectory(prefix="test_gui_ob_nb_iso_")
            iso = Path(self._iso_tmp.name)
        from analysis.trend30 import adapter as _adapter
        self._adapter = _adapter
        self._saved_tags_dir = gui._TAGS_DISK_DIR
        self._saved_tags_disk = dict(gui._TAGS_DISK)
        self._saved_tags_one = dict(gui._TAGS_ONE_CACHE)
        self._saved_tags_cache = dict(gui._TAGS_CACHE)
        self._saved_tags_running = set(gui._TAGS_RUNNING)
        self._saved_snap_dir = _adapter._SNAP_DIR
        self._saved_snap = {
            "raw": dict(_adapter._RAW),
            "cache": dict(_adapter._CACHE),
            "pending": {k: dict(v) for k, v in _adapter._SNAP_PENDING.items()},
            "loaded": _adapter._SNAP_LOADED,
            "at": _adapter._SNAP_AT,
        }
        gui._TAGS_DISK_DIR = iso / "stock_tags"
        gui._TAGS_DISK_DIR.mkdir(parents=True, exist_ok=True)
        with gui._TAGS_DISK_LOCK:
            gui._TAGS_DISK.clear()
            gui._TAGS_DISK.update({"date": None, "mtime": None, "map": {},
                                   "dirty": 0, "last_flush": 0.0})
        gui._TAGS_ONE_CACHE.clear()
        gui._TAGS_CACHE.clear()
        gui._TAGS_RUNNING.clear()
        _adapter._SNAP_DIR = str(iso / "trend30_slot")
        Path(_adapter._SNAP_DIR).mkdir(parents=True, exist_ok=True)
        _adapter._RAW.clear()
        _adapter._CACHE.clear()
        _adapter._SNAP_PENDING.clear()
        _adapter._SNAP_LOADED = None
        _adapter._SNAP_AT = 0.0
        self._patches = []

        def _start(target, side_effect=None, return_value=()):
            kw = {"return_value": return_value} if side_effect is None else {"side_effect": side_effect}
            p = mock.patch(target, **kw)
            p.start()
            self._patches.append(p)

        # 外部副作用：30min 取数返回空帧（get_trend30 快速走错误分支、不写快照/不出网）、
        # QuoteBus 桩空、辅助预热线程桩掉。
        from analysis.trend30 import adapter as _ad
        _p = mock.patch.object(_ad, "_fetch_30min", lambda *a, **k: _empty_df())
        _p.start(); self._patches.append(_p)
        _start("core.market_data.quote_bus.get_quotes", return_value={})
        for name in ("_kick_pb_struct_warm", "_kick_ma_reclaim_warm",
                     "_kick_cold_chart_warm"):
            _p = mock.patch.object(gui.Api, name, return_value=None)
            _p.start(); self._patches.append(_p)

    def _wait_bg_threads(self):
        import threading
        # 必须等本用例新起的**所有**线程（含 load_stock_tags_batch 里未命名的
        # `threading.Thread(target=_bg)`），否则恢复 mock/沙箱根目录后它仍可写生产缓存/出网。
        deadline = time.time() + 60.0
        alive = []
        while time.time() < deadline:
            alive = [t for t in threading.enumerate()
                     if t.is_alive() and t is not threading.main_thread()
                     and t.ident not in self._threads_before]
            if not alive:
                return
            for t in alive:
                t.join(timeout=0.2)
        raise AssertionError("OB 非阻塞测试后台线程未在 60s 内退出: %s"
                             % [t.name for t in alive])

    def tearDown(self):
        self._wait_bg_threads()
        for p in reversed(self._patches):
            p.stop()
        gui._load_json = self._orig_load_json
        gui._fetch_min_bars_disk = self._orig_min_disk
        gui._M30_SNAP_CACHE.clear()
        gui._M30_SNAP_CACHE.update(self._saved_m30)
        self.api._stock_chart_cache = self._saved_cache
        gui._TAGS_DISK_DIR = self._saved_tags_dir
        with gui._TAGS_DISK_LOCK:
            gui._TAGS_DISK.clear()
            gui._TAGS_DISK.update(self._saved_tags_disk)
        gui._TAGS_ONE_CACHE.clear(); gui._TAGS_ONE_CACHE.update(self._saved_tags_one)
        gui._TAGS_CACHE.clear(); gui._TAGS_CACHE.update(self._saved_tags_cache)
        with gui._TAGS_LOCK:
            gui._TAGS_RUNNING.clear()
            gui._TAGS_RUNNING.update(self._saved_tags_running)
        self._adapter._SNAP_DIR = self._saved_snap_dir
        self._adapter._RAW.clear(); self._adapter._RAW.update(self._saved_snap["raw"])
        self._adapter._CACHE.clear(); self._adapter._CACHE.update(self._saved_snap["cache"])
        self._adapter._SNAP_PENDING.clear()
        self._adapter._SNAP_PENDING.update(self._saved_snap["pending"])
        self._adapter._SNAP_LOADED = self._saved_snap["loaded"]
        self._adapter._SNAP_AT = self._saved_snap["at"]
        if self._iso_tmp is not None:
            self._iso_tmp.cleanup()

    def test_01_冷启动立即返回不阻塞(self):
        # 2026-10-10：load_ob_analysis 改 SWR——冷启动**起后台算 + 立即返回 pending 占位**，
        # 不再在主线程同步算（逐只 KDJ/CCI/标签 + 竞争预热线程，实测 9~11s）。
        t = time.perf_counter()
        r = self.api.load_ob_analysis()
        dt = time.perf_counter() - t
        self.assertLess(dt, 0.5, f"冷启动阻塞了 {dt:.2f}s，疑似仍同步算")
        self.assertEqual(len(r.get("stocks", [])), 0, "冷启动占位不应有体检行")
        self.assertTrue(r.get("pending"), "冷启动应返回 pending（后台算、前端重拉）")

    def test_02_缓存就绪后出结果(self):
        # 纯函数 `_load_ob_analysis_impl` 校验「读缓存出结果」；wrapper 只保证非阻塞。
        for c in ("000001", "600000"):
            self.api._stock_chart_cache[f"{self._today}_{c}"] = (datetime.now(), _fake_chart())
        t = time.perf_counter()
        self.api.load_ob_analysis()          # wrapper：非阻塞
        self.assertLess(time.perf_counter() - t, 0.5, "缓存就绪后 wrapper 仍阻塞")
        r = self.api._load_ob_analysis_impl()
        self.assertEqual(r.get("pending"), None, "全就绪时不应再有 pending")
        codes = {s["code"] for s in r.get("stocks", [])}
        self.assertEqual(codes, {"000001_A", "600000_B"})

    def test_03_清仓不计入pending(self):
        r = self.api._load_ob_analysis_impl()
        self.assertEqual(r.get("pending"), 2, "已清仓(qty=0)不应计入 pending")


if __name__ == "__main__":
    unittest.main(verbosity=2)
