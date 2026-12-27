# -*- coding: utf-8 -*-
"""极冰点硬核防御前向影子：自然起点/选股/退出/幂等 单元测试（离线临时目录）。"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_ice_defense_shadow as S  # noqa: E402


def _weekdays(start, end):
    cur = date.fromisoformat(start)
    e = date.fromisoformat(end)
    out = []
    while cur <= e:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


class TestOscIceDefenseShadow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.days = _weekdays("2026-09-01", "2026-12-29")
        # calendar
        cal_fp = self.root / S.CAL_REL
        cal_fp.parent.mkdir(parents=True, exist_ok=True)
        cal_fp.write_text(json.dumps({"rows": [{"date": d} for d in self.days]}), encoding="utf-8")
        # composite: 12-25 prev_comp=18 (触发 12-28)，12-28 comp=35 (触发 12-29 退出)
        comp = {}
        for d in self.days:
            comp[d] = {"comp": 40.0, "sent_ma": 45.0}
        comp["2026-12-25"] = {"comp": 18.0, "sent_ma": 25.0}
        comp["2026-12-28"] = {"comp": 35.0, "sent_ma": 40.0}
        cp = self.root / S.COMP_REL
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps(comp), encoding="utf-8")
        # industry map (meta universe)
        ind = self.root / S.IND_REL
        ind.parent.mkdir(parents=True, exist_ok=True)
        codes = ["600001", "600002", "600003", "600004", "600005", "600006"]
        lines = ["代码,名称,行业名称"]
        for i, c in enumerate(codes):
            lines.append(f"{c},测试{i},银行")
        ind.write_text("\n".join(lines), encoding="utf-8")
        # dividend: five codes yield>=4%, one yield 2%; annual report announced before 12-25
        rows = []
        for c in codes[:5]:
            rows.append({"SECURITY_CODE": c, "REPORT_DATE": "2024-12-31 00:00:00",
                         "PLAN_NOTICE_DATE": "2025-04-01 00:00:00", "DIVIDENT_RATIO": 0.05,
                         "ASSIGN_PROGRESS": "实施分配"})
        rows.append({"SECURITY_CODE": "600006", "REPORT_DATE": "2024-12-31 00:00:00",
                     "PLAN_NOTICE_DATE": "2025-04-01 00:00:00", "DIVIDENT_RATIO": 0.02,
                     "ASSIGN_PROGRESS": "实施分配"})
        divp = self.root / S.DIV_REL
        divp.parent.mkdir(parents=True, exist_ok=True)
        divp.write_text(json.dumps({"2024-12-31": rows}), encoding="utf-8")
        # klines: deterministic; low-vol ranking 600001..600005; exits 12-29 open +2%
        kdir = self.root / S.KLINE_REL
        kdir.mkdir(parents=True, exist_ok=True)
        for k, c in enumerate(codes):
            amp = 0.001 * (k + 1) if k < 5 else 0.0005
            closes, opens = [], []
            px = 10.0
            for i, d in enumerate(self.days):
                if i > 0:
                    sign = 1 if i % 2 == 0 else -1
                    px = px * (1 + sign * amp)
                closes.append(round(px, 4))
                opens.append(round(px * 1.001, 4))
            # set 12-28 / 12-29 opens explicitly
            i28 = self.days.index("2026-12-28")
            i29 = self.days.index("2026-12-29")
            opens[i28] = 10.0
            opens[i29] = 10.2  # +2%
            rows_k = [{"date": d, "open": opens[i], "close": closes[i],
                       "high": max(opens[i], closes[i]), "low": min(opens[i], closes[i]),
                       "volume": 100000.0}
                      for i, d in enumerate(self.days)]
            (kdir / f"{c}.json").write_text(json.dumps({"rows": rows_k}), encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_not_started_before_natural_start(self):
        r = S.record_day("2026-12-25", root=self.root)
        self.assertEqual(r["status"], "not_started")
        self.assertEqual(r["reason"], "before_start_date")

    def test_trigger_picks_and_exit_then_idempotent(self):
        r = S.record_day("2026-12-28", root=self.root)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["prev_comp"], 18.0)
        for arm in ("extreme_def", "formal_def"):
            self.assertTrue(r["arms"][arm]["trigger"])
            self.assertTrue(r["arms"][arm]["entered"])
        rec = json.loads((self.root / S.OUT_REL / "records" / "2026-12-28.json").read_text(encoding="utf-8"))
        picks = rec["arms"]["extreme_def"]["open_position"]["picks"]
        self.assertEqual([p["code"] for p in picks], ["600001", "600002", "600003", "600004"])
        # 12-29: prev comp=35 >30 → 开盘卖出
        r2 = S.record_day("2026-12-29", root=self.root)
        self.assertTrue(r2["arms"]["extreme_def"]["exited"])
        summary = S.build_summary(root=self.root)
        closed = summary["arms"]["extreme_def"]["closed"]
        self.assertEqual(closed["n_events"], 1)
        self.assertAlmostEqual(closed["mean_ret"], 1.90, delta=0.1)  # +2% gross - fees ≈ 1.90%
        # 幂等
        again = S.record_day("2026-12-29", root=self.root)
        self.assertEqual(again["status"], "ok")
        summary2 = S.build_summary(root=self.root)
        self.assertEqual(summary2["arms"]["extreme_def"]["closed"]["n_events"], 1)


if __name__ == "__main__":
    unittest.main()
