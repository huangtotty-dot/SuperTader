# -*- coding: utf-8 -*-
"""盘中「箱体突破」快速播报（2026-12-01 owner：如何及时报出箱体突破）。

契约：
  ① 箱顶按**已完成日线**预计算，套用与 30 分钟轮询完全相同的两道箱体闸
     （跨度 ≥60 自然日、近 60 日 ≥20 日在箱内）；
  ② 每拍只做价格比较：`昨收 ≤ 箱顶 < 现价`、突破 +0.3%~3%、当日涨幅 ≤7%；
  ③ 与 30 分钟轮询共用去重档 ⇒ 同一只票一天只报一次；共用飞书开关；
  ④ 任何异常只记日志，不把线程打挂。

铁律：全离线（行情/箱体/推送全部打桩），不碰真实飞书与网络。
运行：python -m pytest tests/phase3/test_box_breakout_watch.py -q
"""
import sys
from pathlib import Path

import pandas as pd
import pytest

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

import core.box_breakout_watch as B  # noqa: E402
import core.hunter_poll as HP  # noqa: E402
import core.stage_gate as SG  # noqa: E402


def _rows(n=40):
    return [{"date": f"2026-11-{i % 28 + 1:02d}", "open": 10.0, "high": 10.1,
             "low": 9.9, "close": 10.0, "volume": 1e5} for i in range(n)]


class TestBuildBoxMap:
    def test_只收合格箱体(self, monkeypatch):
        monkeypatch.setattr(B._hp, "completed_daily_hist",
                            lambda code, today: _rows())
        monkeypatch.setattr(B, "_box_for", lambda hist, min_bars=30: {
            "high": 10.5, "low": 9.5, "width": 10.0, "days": 80})
        monkeypatch.setattr(B, "_cons_bars", lambda hist, box: 25)
        m = B.build_box_map(["600000", "600001_1"], "2026-12-01")
        assert set(m) == {"600000", "600001"}
        assert m["600000"]["top"] == 10.5 and m["600000"]["cons"] == 25

        monkeypatch.setattr(B, "_box_for", lambda hist, min_bars=30: {
            "high": 10.5, "low": 9.5, "width": 10.0, "days": 59})
        assert B.build_box_map(["600000"], "2026-12-01") == {}, "跨度不足不收录"

        monkeypatch.setattr(B, "_box_for", lambda hist, min_bars=30: {
            "high": 10.5, "low": 9.5, "width": 10.0, "days": 80})
        monkeypatch.setattr(B, "_cons_bars", lambda hist, box: 19)
        assert B.build_box_map(["600000"], "2026-12-01") == {}, "箱内天数不足不收录"

    def test_取数失败跳过不抛(self, monkeypatch):
        monkeypatch.setattr(B._hp, "completed_daily_hist",
                            lambda c, today: (_ for _ in ()).throw(RuntimeError("boom")))
        assert B.build_box_map(["600000"], "2026-12-01") == {}


class TestDetect:
    BOX = {"600000": {"top": 10.0, "width": 10.0, "days": 80, "cons": 25}}

    @staticmethod
    def _q(price, prev, vr=1.2):
        return {"600000": {"name": "浦发银行", "price": price,
                           "pre_close": prev, "vol_ratio": vr}}

    def test_命中(self):
        hits = B.detect_breakouts(self.BOX, self._q(10.20, 9.90))
        assert len(hits) == 1 and hits[0]["code"] == "600000"
        assert hits[0]["pct"] == pytest.approx(2.0, abs=0.01)

    def test_各道闸(self):
        # 昨收 > 箱顶（已在上面）⇒ 不算突破
        assert B.detect_breakouts(self.BOX, self._q(10.20, 10.05)) == []
        # 幅度 <0.3%
        assert B.detect_breakouts(self.BOX, self._q(10.01, 9.90)) == []
        # 幅度 >3%
        assert B.detect_breakouts(self.BOX, self._q(10.40, 9.90)) == []
        # 当日涨幅 >7%
        assert B.detect_breakouts(self.BOX, self._q(10.20, 9.40)) == []
        # 价格还没过箱顶
        assert B.detect_breakouts(self.BOX, self._q(9.99, 9.80)) == []


class TestTick:
    def _patch(self, monkeypatch, tmp_path):
        monkeypatch.setattr(HP, "_BK_DEDUP_FP", str(tmp_path / "bk.json"))
        monkeypatch.setattr(HP, "_breakout_feishu_enabled", lambda: True)
        monkeypatch.setattr(SG, "filter_bull", lambda hits: (hits, []))
        calls = []

        def _push(res, date_str=None, now=None):
            calls.append(res)
            return True
        monkeypatch.setattr(HP, "push_breakouts", _push)
        return calls

    def test_推送一次且去重(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path)
        boxmap = {"600000": {"top": 10.0, "width": 10.0, "days": 80, "cons": 25}}
        q = {"600000": {"name": "浦发银行", "price": 10.2, "pre_close": 9.9}}
        assert B.tick(boxmap, "2026-12-01", 60, quotes=q) == 1
        assert len(calls) == 1 and calls[0]["breakouts"][0]["code"] == "600000"
        # 同一只票同一天第二次 ⇒ 去重，不能再推
        assert B.tick(boxmap, "2026-12-01", 60, quotes=q) == 0
        assert len(calls) == 1
        # 换一天 ⇒ 可以再报
        assert B.tick(boxmap, "2026-12-02", 60, quotes=q) == 1

    def test_开关关闭不推(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path)
        monkeypatch.setattr(HP, "_breakout_feishu_enabled", lambda: False)
        boxmap = {"600000": {"top": 10.0, "width": 10.0, "days": 80, "cons": 25}}
        q = {"600000": {"name": "x", "price": 10.2, "pre_close": 9.9}}
        assert B.tick(boxmap, "2026-12-01", 60, quotes=q) == 0
        assert calls == []

    def test_多头过滤后为空不推(self, monkeypatch, tmp_path):
        calls = self._patch(monkeypatch, tmp_path)
        monkeypatch.setattr(SG, "filter_bull", lambda hits: ([], hits))
        boxmap = {"600000": {"top": 10.0, "width": 10.0, "days": 80, "cons": 25}}
        q = {"600000": {"name": "x", "price": 10.2, "pre_close": 9.9}}
        assert B.tick(boxmap, "2026-12-01", 60, quotes=q) == 0
        assert calls == []


class TestWiring:
    def test_main启动与开关(self):
        src = (_ROOT / "main.py").read_text(encoding="utf-8")
        assert "_start_box_breakout_watch" in src and "_start_box_breakout_watch()" in src
        hw = (_ROOT / "core" / "hunter_watch.py").read_text(encoding="utf-8")
        assert "def _start_box_breakout_watch" in hw
        assert "notify_on_hunter_breakout" in hw or "_breakout_feishu_enabled" in hw
        assert "box_breakout_watch_sec" in hw

    def test_行情必走QuoteBus(self):
        """铁律③：新模块不得直连 TencentProvider；行情一律走共享总线。"""
        src = (_ROOT / "core" / "box_breakout_watch.py").read_text(encoding="utf-8")
        assert "quote_bus" in src and "get_quotes" in src
        assert "TencentProvider()" not in src
