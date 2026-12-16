# -*- coding: utf-8 -*-
"""盘中实时 · 全市场今日 vs 昨日「累计增量/缩量」图（2026-12-16 owner）。

口径：
  · 历史分钟点 = load_market_turnover().intraday：bars（今日逐分钟成交额）/ prev_bars（昨日），
    各自累加后相减 → 累计量差（亿）；>0 红面积（增量/放量）、<0 绿面积（缩量）。
  · 末端实时点 = load_turnover_live（盘中 src="插值" 才把曲线延长到当前时刻；
    收盘后 hm 是墙钟如 20:41，不能加进交易时轴）。
  · 挂在「盘中状态」卡下方（#liveBody），随 renderLive 每 10s 重画；节点复用不闪。

运行：python -m pytest tests/phase3/test_turnover_delta_chart.py -q
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
NODE = shutil.which("node")


def _extract_fn(name: str) -> str:
    i = _JS.index(f"function {name}(")
    depth = 0
    for j in range(i, len(_JS)):
        ch = _JS[j]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return _JS[i:j + 1]
    raise AssertionError(name)


def test_frontend_wiring():
    assert "function _buildTurnoverDeltaData(" in _JS
    assert "function drawTurnoverDelta(" in _JS
    assert 'id="turnoverDeltaSlot"' in _JS
    assert 'id="turnoverDeltaChart"' in _JS
    assert "drawTurnoverDelta();" in _JS
    assert 'apiCall("load_market_turnover")' in _JS
    assert 'apiCall("load_turnover_live")' in _JS
    assert "增量（放量）" in _JS and "缩量" in _JS
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS


def _run(py_payload: str) -> dict:
    js = (_extract_fn("_buildTurnoverDeltaData") + "\n"
          + "const [t,lv]=" + py_payload + ";\n"
          + "const r=_buildTurnoverDeltaData(t,lv);\n"
          + "process.stdout.write(JSON.stringify(r));")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "t.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([NODE, str(fp)], timeout=30)
    return json.loads(out.decode("utf-8"))


if NODE:
    def test_intraday_cumulative_diff_and_live_endpoint():
        t = {"intraday": {"day": "2026-12-16", "prev_day": "2026-12-15",
                          "bars": [["09:31", 100e8], ["09:32", 200e8]],
                          "prev_bars": [["09:31", 150e8], ["09:32", 150e8], ["09:33", 100e8]]}}
        lv = {"available": True, "amount": 350e8, "base": 320e8, "delta": 30e8,
              "hm": "09:33", "src": "插值", "label": "vs昨日同期"}
        r = _run(json.dumps([t, lv]))
        assert r["slots"] == ["09:31", "09:32", "09:33"], r
        # 09:31: 100-150=-50; 09:32: 300-300=0; 09:33: live delta 30e8 = +30 亿
        assert r["diff"] == [-50.0, 0.0, 30.0], r["diff"]
        assert r["lastDiff"] == 30.0

    def test_after_close_ignores_wallclock_hm():
        t = {"intraday": {"day": "2026-12-16", "prev_day": "2026-12-15",
                          "bars": [["14:59", 10e8], ["15:00", 20e8]],
                          "prev_bars": [["14:59", 15e8], ["15:00", 10e8]]}}
        lv = {"available": True, "amount": 30e8, "base": 25e8, "delta": 5e8,
              "hm": "20:41", "src": "全日", "label": "vs昨日全日"}
        r = _run(json.dumps([t, lv]))
        assert "20:41" not in r["slots"], "收盘后墙钟时刻不能加进交易时轴"
        assert r["diff"] == [-5.0, 5.0], r["diff"]

    def test_waiting_when_no_today_bars():
        t = {"intraday": {"day": "2026-12-16", "prev_day": "2026-12-15",
                          "bars": [], "prev_bars": [["09:31", 150e8]]}}
        r = _run(json.dumps([t, None]))
        assert r.get("waiting") is True
