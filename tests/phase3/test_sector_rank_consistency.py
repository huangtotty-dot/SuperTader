# -*- coding: utf-8 -*-
"""板块卡片排名 vs 星轨图排名一致性（2026-12-03）。

daily_summary 的 `排名` 字段是多写入方留下的旧值（会出现 1,2,10,27… 非连续）；
星轨现在按当日平均分重算名次，必须与卡片（平均分排序）一致。
"""
import json
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402


class TestSectorRankConsistency(unittest.TestCase):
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
