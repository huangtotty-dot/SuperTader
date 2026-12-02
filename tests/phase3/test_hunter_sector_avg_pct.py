# -*- coding: utf-8 -*-
"""选股猎手 · 板块汇总显示「平均涨幅」（2026-12-01 owner）。

口径：板块内**涨幅有效**的成分股等权平均（缺数据/NaN 的票不参与，避免被兜底的 0 拖低）；
历史视图没有实时价 ⇒ 不下发假值（前端显示 —）。纯展示，不参与任何判定。

运行：python -m pytest tests/phase3/test_hunter_sector_avg_pct.py -q
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

import gui  # noqa: E402

_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_PY = (_ROOT / "gui.py").read_text(encoding="utf-8")


class TestSectorAvgPct:
    def test_只用有效涨幅且等权(self):
        stocks = [
            {"change_pct": 2.0, "pct_valid": True},
            {"change_pct": -1.0, "pct_valid": True},
            {"change_pct": 0.0, "pct_valid": False},     # 数据缺失兜成的 0：不参与
            {"change_pct": 99.0, "pct_valid": False},
            {"change_pct": None, "pct_valid": True},     # 非法值：跳过
        ]
        avg, n = gui._sector_avg_pct(stocks)
        assert n == 2 and avg == 0.5, (avg, n)

    def test_全部无效返回None(self):
        assert gui._sector_avg_pct([]) == (None, 0)
        assert gui._sector_avg_pct([{"change_pct": 0.0, "pct_valid": False}]) == (None, 0)
        assert gui._sector_avg_pct(None) == (None, 0)

    def test_保留两位(self):
        avg, n = gui._sector_avg_pct([
            {"change_pct": 1.234, "pct_valid": True},
            {"change_pct": 2.345, "pct_valid": True},
        ])
        assert n == 2 and avg == 1.79


class TestWiring:
    def test_后端下发与历史视图(self):
        assert '"change_pct": _pct, "pct_valid": _pct_ok,' in _PY
        assert 'row["平均涨幅"] = _avg_pct' in _PY
        assert "_sector_avg_pct(sector_stocks.get(cat, []))" in _PY
        # 历史视图无实时价 ⇒ 不伪造 0.00%
        assert '"平均涨幅": None, "涨幅样本": 0,' in _PY

    def test_前端渲染(self):
        i = _JS.index("function renderHunter(h)")
        seg = _JS[i:_JS.index("\nfunction ", i + 10)]
        assert 'r["平均涨幅"]' in seg
        assert "均涨" in seg
        assert "均涨 —" in seg, "无数据要显示 —，不能显示 +0.00%"
