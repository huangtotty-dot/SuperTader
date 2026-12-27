# -*- coding: utf-8 -*-
"""板块卡片排名 vs 星轨图排名一致性（2026-12-03）。

daily_summary 的 `排名` 字段是多写入方留下的旧值（会出现 1,2,10,27… 非连续）；
星轨现在按当日平均分重算名次，必须与卡片（平均分排序）一致。

2026-12-27 回归环境隔离：`load_sector_constellation` 会合并 `load_sector_box()`，
后者冷当日缓存时会起 `sector-box` 后台线程实算并写 `_SECTOR_BOX_FP`（生产
`t_io/cache/sector_box.json`，并 `tmp.replace` 覆盖旧日文件）。本测试只验排名口径，
现把 `_SECTOR_BOX_FP` 重定向到独立沙箱、隔离/还原 `_SECTOR_BOX_MEM/_SECTOR_BOX_RUN`，
并用确定性合成 rows 替换 `_compute_sector_box`（SWR 调度/落盘仍真实执行），
teardown 先等 `sector-box` 线程退出再恢复全局状态。
"""
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402


class TestSectorRankConsistency(unittest.TestCase):
    def setUp(self):
        import tempfile
        import threading
        from datetime import datetime
        self._threads_before = {t.ident for t in threading.enumerate()}
        env_root = os.environ.get("REGRESSION_ISOLATION_SANDBOX")
        if env_root:
            self._box_tmp = None
            box_dir = Path(env_root) / "sector_box_case"
            box_dir.mkdir(parents=True, exist_ok=True)
        else:
            self._box_tmp = tempfile.TemporaryDirectory(prefix="test_sector_box_")
            box_dir = Path(self._box_tmp.name)
        self._saved_fp = gui.Api._SECTOR_BOX_FP
        with gui.Api._SECTOR_BOX_LOCK:
            self._saved_mem = dict(gui.Api._SECTOR_BOX_MEM)
            self._saved_run = dict(gui.Api._SECTOR_BOX_RUN)
            gui.Api._SECTOR_BOX_FP = box_dir / "sector_box.json"
            gui.Api._SECTOR_BOX_MEM.clear()
            gui.Api._SECTOR_BOX_MEM.update({"ts": 0.0, "key": None, "val": None})
            gui.Api._SECTOR_BOX_RUN.clear()
            gui.Api._SECTOR_BOX_RUN.update({"running": False})
        self._today = datetime.now().strftime("%Y-%m-%d")

        def _fake_compute(api_self, *a, **k):
            return {"date": self._today,
                    "computed_at": "12:00:00",
                    "rows": {"测试板块": {"osc": True, "pos": 50.0, "amp": 8.0,
                                     "slope": 0.0, "up_dist": 5.0, "dn_dist": 5.0,
                                     "no_break": True, "days": 40}}}

        self._compute_patch = mock.patch.object(gui.Api, "_compute_sector_box",
                                                 _fake_compute)
        self._compute_patch.start()
        # LIFO cleanup：先等后台线程收尾 → 再停桩 → 再恢复全局状态
        self.addCleanup(self._restore_sector_box)
        self.addCleanup(self._compute_patch.stop)
        self.addCleanup(self._wait_sector_box_threads)

    def _wait_sector_box_threads(self):
        import threading
        import time
        deadline = time.time() + 20.0
        while time.time() < deadline:
            alive = [t for t in threading.enumerate()
                     if t.is_alive() and t.ident not in self._threads_before
                     and t.name == "sector-box"]
            if not alive:
                return
            for t in alive:
                t.join(timeout=0.2)
        raise AssertionError("sector-box 后台线程未在 20s 内退出")

    def _restore_sector_box(self):
        with gui.Api._SECTOR_BOX_LOCK:
            gui.Api._SECTOR_BOX_FP = self._saved_fp
            gui.Api._SECTOR_BOX_MEM.clear()
            gui.Api._SECTOR_BOX_MEM.update(self._saved_mem)
            gui.Api._SECTOR_BOX_RUN.clear()
            gui.Api._SECTOR_BOX_RUN.update(self._saved_run)
        if self._box_tmp is not None:
            self._box_tmp.cleanup()

    def test_最后一日星轨名次按平均分连续(self):
        r = gui.Api().load_sector_constellation(3)
        secs = r.get("sectors") or []
        if not secs:
            self.skipTest("无 star data")
        last = max(p["ymd"] for s in secs for p in s["points"])
        pts = [(p["rank"], p["score"], s["name"]) for s in secs
               for p in s["points"] if p["ymd"] == last]
        pts.sort()
        self.assertEqual([x[0] for x in pts], list(range(1, len(pts) + 1)),
                         "最后一日名次必须是 1..N 连续")
        self.assertEqual([x[1] for x in pts], sorted((x[1] for x in pts), reverse=True),
                         "名次必须按平均分降序")

    def test_与daily_summary平均分排序一致(self):
        fp = Path(_ROOT) / "stock_hunter" / "history" / "daily_summary.json"
        if not fp.exists():
            self.skipTest("无 daily_summary")
        d = json.loads(fp.read_text(encoding="utf-8"))
        # 与星轨同一“最后交易日”：daily_summary 可能有今日盘前快照（尚未进指数交易日历）
        r0 = gui.Api().load_sector_constellation(1)
        last = max(p["ymd"] for s in (r0.get("sectors") or []) for p in s["points"])
        day = last
        alias = {"超节点": "华为产业链", "冰雪经济": "大消费",
                 "有机硅": "化工", "煤化工": "化工"}
        rows = [(alias.get(str(x.get("板块")), str(x.get("板块"))),
                 float(x.get("平均分") or 0)) for x in d[day] if x.get("板块")]
        # 归并旧名后按平均分排序（与星轨同一口径）
        best = {}
        for n, a in rows:
            best[n] = max(best.get(n, -1e9), a)
        want = [n for n, _ in sorted(best.items(), key=lambda kv: (-kv[1], kv[0]))]
        r = r0
        got = [s["name"] for s in sorted(r.get("sectors") or [], key=lambda s: s["last_rank"])]
        self.assertEqual(got, want)


if __name__ == "__main__":
    unittest.main(verbosity=2)
