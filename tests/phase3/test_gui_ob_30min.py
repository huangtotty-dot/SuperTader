# -*- coding: utf-8 -*-
"""持仓体检 `load_ob_analysis` 30 分钟口径 + **主线程零计算** 的离线单测（2026-10-09）。**全离线**。

背景：体检判定走 30min（趋势=30min 状态机；判定=30min 顶部/底背离特征）。其中 `evaluate_bars`
单只 ~300ms，7 只 ~2s ⇒ **绝不能在 pywebview 主线程算**（实测 load_ob_analysis 冷启动 5.4s）。
改为：主线程只读 `_M30_SNAP_CACHE`，miss → 判定显示「计算中」+ `m30_pending`（前端 3s 快速重拉），
由后台 `_warm_ob_m30_disk`（磁盘）/`refresh_ob_m30`（在线）填充。

断言：
  T1 冷启动（快照未热）：**立即返回**、`m30_pending` 置位、判定=pending —— 证主线程不算 30min。
  T1b 快照就绪后：trend_src=30min、top_features.ok、verdict 合法，且 `_fetch_30min`（网络）**从未被调用**。
  T2 无 30min 数据：trend 回退日线、top_features 不可用；仍零网络。
  T3 趋势列与行内趋势标签**同源一致**。

铁律：全离线。补桩 `_load_json`/磁盘分钟层；`analysis.trend30.adapter._fetch_30min` 打成抛异常。
运行：python -m unittest tests.phase3.tesgui_ob_30min
"""
import os
import sys
import time as _time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402,F401
import pandas  # noqa: E402,F401
import analysis.indicators  # noqa: E402,F401  预热 `_stock_tags_from_df` 内的懒加载(~1.4s 一次性)
import gui  # noqa: E402
from analysis.trend30 import adapter as _adapter  # noqa: E402

_CODE = "000001"


def _empty_df():
    return pandas.DataFrame()


def _m30_uptrend(days=45, base=10.0, step=0.01):
    """构造一段稳定上行的 30min bars（8 根/日），跨多日 ⇒ 30min 状态机可判 BULL=up。"""
    rows, px = [], base
    times = ["10:00", "10:30", "11:00", "11:30", "13:30", "14:00", "14:30", "15:00"]
    for d in range(days):
        day = f"2026-01-{(d % 28) + 1:02d}"
        for hm in times:
            px += step
            rows.append({"time": f"{day} {hm}:00", "open": px - 0.005, "high": px + 0.02,
                         "low": px - 0.02, "close": px, "volume": 1000.0})
    return pandas.DataFrame(rows)


def _fake_chart(n=400, close=10.0):
    ohlc = [[close, close, close - 0.1, close + 0.1] for _ in range(n)]  # [open, close, low, high]
    dates = [(datetime(2026, 1, 1) + pandas.Timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]
    return {
        "available": True,
        "period_data": {"daily": {
            "dates": dates,
            "ohlc": ohlc,
            "volume": [1000.0] * n,
            "rsi": [50.0] * n,
            "macd": {"dif": [0.0] * n},
            "boll": {"up": [close + 1.0] * n},
        }},
        "channel": {"direction": "flat"},
    }


class TestObM30(unittest.TestCase):
    def setUp(self):
        import tempfile
        import threading
        self._threads_before = {t.ident for t in threading.enumerate()}
        self.api = gui.Api()
        self._orig_load_json = gui._load_json
        self._orig_min_disk = gui._fetch_min_bars_disk
        self._orig_fetch30 = _adapter._fetch_30min
        self._orig_mins_cache = dict(gui._MIN_BARS_CACHE)
        self._saved_m30 = dict(gui._M30_SNAP_CACHE)
        self._saved_chart = dict(getattr(self.api, "_stock_chart_cache", {}))
        # 2026-12-27 回归环境隔离：`_load_ob_analysis_impl` 会起 `ob-scan`/`tags` 后台线程，
        # 经 `_pool_rows_compute → load_stock_tags_batch → _stock_tags_one(offline=True)` 写
        # 当日 `stock_tags` 并删除非当日文件；`_stock_tags_from_df → _trend30_trend → get_trend30`
        # 写 `trend30_slot` 快照并淘汰旧 slot。测试期间重定向两根目录到独立临时沙箱，保存/
        # 恢复全部相关全局状态；tearDown 先等后台线程退出再恢复 mock/全局状态。
        self._iso_tmp = None
        env_root = os.environ.get("REGRESSION_ISOLATION_SANDBOX")
        if env_root:
            iso = Path(env_root)
        else:
            self._iso_tmp = tempfile.TemporaryDirectory(prefix="test_gui_ob30_iso_")
            iso = Path(self._iso_tmp.name)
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

        gui._load_json = lambda p, d=None: (
            {"000001_A": {"name": "甲", "qty": 100}} if str(p) == str(gui.HOLDINGS_MANUAL)
            else (d if d is not None else {}))
        # 后台 tags 批算会调 quote_bus.get_quotes([...], 60) 补 PE/PB；测试期桩为空 dict，
        # 避免 QuoteBus 后台刷新/原子替换写生产 t_io/state/quote_bus.json + 出网。
        self._qb_patch = mock.patch(
            "core.market_data.quote_bus.get_quotes", return_value={})
        self._qb_patch.start()
        # 本用例不验辅助预热（结构/均线回站/冷图表）；它们在后台会出网并留下未关闭
        # SSL 套接字/延迟后台任务，统一桩为 no-op 保持测试全离线。
        self._kick_patches = []
        for _name in ("_kick_pb_struct_warm", "_kick_ma_reclaim_warm",
                      "_kick_cold_chart_warm"):
            _p = mock.patch.object(gui.Api, _name, return_value=None)
            _p.start()
            self._kick_patches.append(_p)

        def _boom(*a, **k):           # 网络层：一旦被调用即失败（证明 OB 热路径零网络）
            raise AssertionError("OB 热路径不应调用网络 _fetch_30min")
        _adapter._fetch_30min = _boom
        gui._MIN_BARS_CACHE.clear()
        gui._M30_SNAP_CACHE.clear()

        self._today = datetime.now().strftime("%Y-%m-%d")
        self.api._stock_chart_cache = {f"{self._today}_{_CODE}": (datetime.now(), _fake_chart())}

    def _wait_bg_threads(self):
        import threading
        import time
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
        raise AssertionError("OB 测试后台线程未在 60s 内退出: %s"
                             % [t.name for t in alive])

    def tearDown(self):
        # 先等本用例起的后台线程（ob-analysis/ob-scan/tags/...）收尾，再恢复 mock 与沙箱目录，
        # 避免恢复后延迟写生产缓存。
        self._wait_bg_threads()
        self._qb_patch.stop()
        for _p in self._kick_patches:
            _p.stop()
        gui._load_json = self._orig_load_json
        gui._fetch_min_bars_disk = self._orig_min_disk
        _adapter._fetch_30min = self._orig_fetch30
        gui._MIN_BARS_CACHE.clear(); gui._MIN_BARS_CACHE.update(self._orig_mins_cache)
        gui._M30_SNAP_CACHE.clear(); gui._M30_SNAP_CACHE.update(self._saved_m30)
        self.api._stock_chart_cache = self._saved_chart
        gui._TAGS_DISK_DIR = self._saved_tags_dir
        with gui._TAGS_DISK_LOCK:
            gui._TAGS_DISK.clear()
            gui._TAGS_DISK.update(self._saved_tags_disk)
        gui._TAGS_ONE_CACHE.clear(); gui._TAGS_ONE_CACHE.update(self._saved_tags_one)
        gui._TAGS_CACHE.clear(); gui._TAGS_CACHE.update(self._saved_tags_cache)
        with gui._TAGS_LOCK:
            gui._TAGS_RUNNING.clear()
            gui._TAGS_RUNNING.update(self._saved_tags_running)
        _adapter._SNAP_DIR = self._saved_snap_dir
        _adapter._RAW.clear(); _adapter._RAW.update(self._saved_snap["raw"])
        _adapter._CACHE.clear(); _adapter._CACHE.update(self._saved_snap["cache"])
        _adapter._SNAP_PENDING.clear(); _adapter._SNAP_PENDING.update(self._saved_snap["pending"])
        _adapter._SNAP_LOADED = self._saved_snap["loaded"]
        _adapter._SNAP_AT = self._saved_snap["at"]
        if self._iso_tmp is not None:
            self._iso_tmp.cleanup()

    def _warm(self, df=None):
        """模拟后台磁盘预热：把持仓的 30min 快照填进 `_M30_SNAP_CACHE`（df 缺省=上行帧）。"""
        gui._M30_SNAP_CACHE[f"{_CODE}_{gui._min_bars_slot()}"] = \
            gui._build_m30_snapshot(_m30_uptrend() if df is None else df)

    def test_01_cold_is_fast_and_pending(self):
        gui._fetch_min_bars_disk = lambda ts_code, freq: _m30_uptrend()
        t0 = _time.perf_counter()
        r = self.api.load_ob_analysis()
        dt = _time.perf_counter() - t0
        self.assertLess(dt, 0.5, f"冷启动阻塞 {dt:.2f}s：主线程不应算 30min（应只读缓存）")
        self.assertTrue(r.get("pending"), "冷启动应返回 pending 占位")
        # 30min 判定语义在纯函数 impl 里：2026-10-10 起 wrapper 只做 SWR，冷启动返空 stocks
        ri = self.api._load_ob_analysis_impl()
        self.assertTrue(ri.get("m30_pending"), "未热时应置 m30_pending 供前端快速重拉")
        self.assertEqual(ri["stocks"][0]["verdict"]["level"], "pending")

    def test_01b_warm_computes_verdict(self):
        gui._fetch_min_bars_disk = lambda ts_code, freq: _m30_uptrend()
        self._warm()
        r = self.api._load_ob_analysis_impl()
        s = r["stocks"][0]
        self.assertIsNone(r.get("m30_pending"), "已热不应再有 m30_pending")
        self.assertEqual(s.get("trend_src"), "30min", "趋势应来自 30min")
        self.assertTrue(s.get("top_features", {}).get("ok"), "30min 顶部特征应可用")
        self.assertIn(s["verdict"]["level"], ("high", "watch", "bull", "none", "na"))
        self.assertTrue(s["verdict"].get("label") and s["verdict"].get("reason"))
        # 2026-12-29：组合风险（ATR + |5日乖离|）字段随体检行下发
        for k in ("risk_score", "risk_alert", "risk_threshold"):
            self.assertIn(k, s, f"体检行缺组合风险字段 {k}")

    def test_02_30min_absent_falls_back_daily(self):
        gui._fetch_min_bars_disk = lambda ts_code, freq: _empty_df()
        self._warm(_empty_df())                       # 无数据 → 快照为 {}（已热但空）
        r = self.api._load_ob_analysis_impl()
        s = r["stocks"][0]
        self.assertEqual(s.get("trend_src"), "daily", "无 30min 数据 → 趋势回退日线")
        self.assertFalse(s.get("top_features", {}).get("ok"), "无 30min → 顶部特征不可用")

    def test_03_trend_agrees_with_tags(self):
        gui._fetch_min_bars_disk = lambda ts_code, freq: _m30_uptrend()
        self._warm()
        s = self.api._load_ob_analysis_impl()["stocks"][0]
        label = s["tags"][0]["label"] if s.get("tags") else None      # 首个标签 = 上行/下行/震荡
        m = {"up": "上行", "down": "下行", "flat": "震荡"}
        self.assertEqual(label, m[s["trend"]], "趋势列与行内趋势标签必须同源一致")

    # ---- 2026-10-30：整列「⚠旧」的修复（午休重启只走磁盘 ⇒ 全用上一交易日的 bars） ----

    def test_04_午休等时段允许出网(self):
        d = datetime.strptime
        self.assertTrue(gui._m30_online_allowed(d("2026-10-30 12:35", "%Y-%m-%d %H:%M")),
                        "午休必须允许在线补：磁盘 30min 停在上一交易日")
        self.assertTrue(gui._m30_online_allowed(d("2026-10-30 10:15", "%Y-%m-%d %H:%M")))
        self.assertTrue(gui._m30_online_allowed(d("2026-10-30 15:45", "%Y-%m-%d %H:%M")),
                        "盘后补刷窗 15:30–16:30 仍在")
        self.assertFalse(gui._m30_online_allowed(d("2026-10-30 16:45", "%Y-%m-%d %H:%M")))
        self.assertFalse(gui._m30_online_allowed(d("2026-10-31 12:00", "%Y-%m-%d %H:%M")),
                         "周末不出网（2026-10-18 卡死约束）")

    def test_05_磁盘快照不许盖掉更新的(self):
        key = "000001_test_slot"
        gui._m30_snap_put(key, {"bar_time": "2026-10-30 11:30:00"})
        gui._m30_snap_put(key, {"bar_time": "2026-10-29 15:00:00"})   # 磁盘（落后）
        self.assertEqual(gui._M30_SNAP_CACHE[key]["bar_time"], "2026-10-30 11:30:00",
                         "磁盘预热不得把在线快照降级成昨天")
        gui._m30_snap_put(key, {"bar_time": "2026-10-30 14:00:00"})   # 更新 → 允许覆盖
        self.assertEqual(gui._M30_SNAP_CACHE[key]["bar_time"], "2026-10-30 14:00:00")

    def test_06_冷启动优先在线(self):
        called = {}
        self.api._kick_ob_m30_online = lambda codes: called.setdefault("online", list(codes))
        self.api._kick_ob_m30_disk = lambda codes: called.setdefault("disk", list(codes))
        with mock.patch.object(gui, "_m30_online_allowed", return_value=True):
            self.api._kick_ob_m30_fill(["000001"])
        self.assertEqual(called.get("online"), ["000001"], "允许出网时冷启动应走在线，而不是磁盘")
        called.clear()
        with mock.patch.object(gui, "_m30_online_allowed", return_value=False):
            self.api._kick_ob_m30_fill(["000001"])
        self.assertEqual(called.get("disk"), ["000001"], "周末/盘后仍走磁盘（不出网）")


class TestObStaleMarker(unittest.TestCase):
    """前端「⚠旧」基准（2026-10-30）：必须按"此刻应有的最新根"判，不能按日历日。"""

    def setUp(self):
        self.js = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")

    def test_01_基准函数存在且按10点30分界(self):
        self.assertIn("function m30ExpectedDate(", self.js)
        i = self.js.index("function m30ExpectedDate(")
        seg = self.js[i:i + 900]
        self.assertIn("10 * 60 + 30", seg, "首个可用根要等 10:30（drop_forming_bar 丢未收盘根）")
        self.assertIn("getDay() === 0 || cur.getDay() === 6", seg, "周末回退到最近工作日")

    def test_02_旧标记改用预期基准(self):
        self.assertIn("const _expAsOf = m30ExpectedDate();", self.js)
        i = self.js.index("const _asofStale =")
        self.assertIn("_expAsOf", self.js[i:i + 120])
        self.assertIn("_asofStale ?", self.js, "单元格里的 ⚠旧 要跟着新判据走")
        self.assertNotIn("_asof.slice(0, 10) !== todayStr()", self.js,
                         "不能再用日历日比较（每天早盘会全表误报）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
