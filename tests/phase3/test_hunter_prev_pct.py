# -*- coding: utf-8 -*-
"""选股猎手 · 个股展开表「昨日涨幅」列（2026-12-01 owner：

「选股猎手 点开个股增加一列 昨日涨幅」）。

口径 = 目标日**前一交易日**的日涨跌幅（收盘 / 前一日收盘 − 1），
纯本地日线缓存、零网络；由 `gui._prev_day_pct` 统一计算，
经 `_hunter_build_conformance` → `s["build_prev_pct"]` 下发，前端 `pctHtml` 渲染。

运行：python -m pytest tests/phase3/test_hunter_prev_pct.py -q
"""
import datetime as _dt
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

import gui  # noqa: E402

_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_PY = (_ROOT / "gui.py").read_text(encoding="utf-8")


def _rows(closes, start="2026-11-20"):
    d0 = _dt.date.fromisoformat(start)
    return [{"date": str(d0 + _dt.timedelta(days=i)), "close": c}
            for i, c in enumerate(closes)]


class TestPrevDayPct:
    def test_目标日那根在缓存时取它前一根(self):
        rows = _rows([10.0, 11.0, 12.0])
        # 目标日 = 最后一根 ⇒ 昨日 = 11.0，前一日 = 10.0
        assert gui._prev_day_pct(rows, rows[-1]["date"]) == 10.0

    def test_盘前缓存只到昨日时取最后两根(self):
        rows = _rows([10.0, 11.0, 12.0])
        # 目标日比缓存末日更晚（盘前/周末）⇒ 昨日 = 最后一根（12/11 − 1）
        v = gui._prev_day_pct(rows, "2026-12-10")
        assert abs(v - 9.09) < 0.01

    def test_下跌取负值且保留两位(self):
        rows = _rows([10.0, 11.0, 10.45])
        assert gui._prev_day_pct(rows, "2026-12-10") == -5.0

    def test_数据不足与非法价格(self):
        assert gui._prev_day_pct([], "2026-12-01") is None
        assert gui._prev_day_pct(_rows([10.0]), "2026-12-01") is None
        assert gui._prev_day_pct([{"date": "2026-11-29", "close": 0},
                                  {"date": "2026-11-30", "close": 10.0},
                                  {"date": "2026-12-01", "close": 10.5}],
                                 "2026-12-01") is None, "前一日收盘为 0 ⇒ 判无，不能算出 ∞"
        assert gui._prev_day_pct(None, "2026-12-01") is None

    def test_目标日之后的行不参与(self):
        """缓存里目标日之后的未来行必须剔除（历史回放不得偷看）。"""
        rows = _rows([9.0, 10.0, 11.0, 99.0], start="2026-11-19")
        rows[3]["date"] = "2026-12-20"
        # 目标日 2026-11-21（第三根）：昨日 = 第二根 10.0 / 第一根 9.0
        assert abs(gui._prev_day_pct(rows, "2026-11-21") - 11.11) < 0.01


class TestWiring:
    def test_后端字段(self):
        assert "_prev_pct = _prev_day_pct(rows, date)" in _PY
        assert '"prev_pct": _prev_pct' in _PY
        assert 's["build_prev_pct"] = c.get("prev_pct")' in _PY

    def test_猎手表头与单元格(self):
        i = _JS.index("function renderHunter(h)")
        seg = _JS[i:_JS.index("\nfunction ", i + 10)]
        assert ">昨日涨幅</th>" in seg
        assert "${pctHtml(s.build_prev_pct)}" in seg
        # 多了一列 ⇒ 子分组头/说明行的 colspan 必须跟着变
        assert 'colspan="15"' in seg
        assert 'colspan="14"' not in seg
