# -*- coding: utf-8 -*-
"""多窗口·上方最近均线被突破 → 该均线连续闪烁（2026-12-16 owner）。

口径：
  · min5/min10 格可见均线 = 日线 MA 横线（it.dma: ma5/13/21/34/55/89/144）；
    其余周期可见均线 = 本周期 MA 曲线（series.mas: p0..p4）。
  · 用上一根收盘价 prev 与最新价 cur：找 prev 上方最近的一条可见均线 y，
    cur > y ⇒ 该线进入闪烁集合；cur <= y ⇒ 熄灭（站上期间持续闪烁）。
  · 同一根同时穿过几条时只闪「上方最近」那一条。

运行：python -m pytest tests/phase3/test_mw_ma_flash.py -q
"""
import json
import os
import shutil
import subprocess
import sys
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
    raise AssertionError(f"{name} 花括号不配平")


def test_frontend_wiring():
    assert "function _mwFlashUpdate(" in _JS
    assert "function _mwFlashLines(" in _JS
    assert "function _mwFlashTick(" in _JS
    assert "function _mwFlashEnsureTimer(" in _JS
    assert "function _mwFlashStopTimer(" in _JS
    assert "_mwFlashUpdate(it, s)" in _JS
    assert "id: \"mw_k\"" in _JS and "id: \"mw_ma\"" in _JS
    assert "|| !!_flKeys[d.key]" in _JS, "闪烁中的日线即使不贴近也要画出来"
    assert "function _mwOption(s, dma, levels, trades, zoom, code" in _JS
    # 缓存版本串：index.html 与 app.js 启动标记对齐
    import re
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS, "app.js 版本串必须与 index.html 对齐"


def _run_js(body: str):
    js = ("let mwPeriod='min5';\nlet _mwFlashState={};\n"
          + _extract_fn("_mwFlashLines") + "\n" + _extract_fn("_mwFlashUpdate") + "\n"
          + body + "\nprocess.stdout.write(JSON.stringify(_mwFlashState));")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "t.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([NODE, str(fp)], timeout=30)
    return json.loads(out.decode("utf-8"))


if NODE:
    def test_breakout_nearest_above_starts_flashing_and_persists():
        """prev=10.2, cur=10.7, 日线 ma5=10.6 / ma13=11.0 ⇒ 上方最近 ma5 被突破 → 只闪 ma5。"""
        st = _run_js("""
const s={ohlc:[[10,10.2,9.9,10.3],[10.2,10.7,10.1,10.8]],volume:[1,1],amount:[1,1]};
const mk=p=>({code:'600000',dma:{ma5:10.6,ma13:11.0,ma21:11.5,ma34:12,ma55:12.5,ma89:13,ma144:14},
              quote:{price:p}});
_mwFlashUpdate(mk(10.7), s);
""")
        keys = list(st["600000|min5"]["keys"].keys())
        assert keys == ["ma5"], keys

    def test_only_nearest_above_flashes_when_jumping_several():
        st = _run_js("""
const s={ohlc:[[10,10.0,9.9,10.1],[10.0,12.0,9.9,12.1]],volume:[1,1],amount:[1,1]};
let it={code:'600000',dma:{ma5:10.5,ma13:11.0,ma21:11.5},quote:{price:12.0}};
_mwFlashUpdate(it, s);
""")
        keys = list(st["600000|min5"]["keys"].keys())
        assert keys == ["ma5"], f"只应闪 prev 上方最近的一条，实际 {keys}"

    def test_falls_back_below_line_stops_flashing():
        st = _run_js("""
const s={ohlc:[[10,10.2,9.9,10.3],[10.2,10.7,10.1,10.8]],volume:[1,1],amount:[1,1]};
let it={code:'600000',dma:{ma5:10.6,ma13:11.0},quote:{price:10.7}};
_mwFlashUpdate(it, s);
const k1=Object.keys(_mwFlashState['600000|min5'].keys);
it={code:'600000',dma:{ma5:10.6,ma13:11.0},quote:{price:10.9}};
_mwFlashUpdate(it, s);
const k2=Object.keys(_mwFlashState['600000|min5'].keys);
it={code:'600000',dma:{ma5:10.6,ma13:11.0},quote:{price:10.4}};
_mwFlashUpdate(it, s);
const k3=Object.keys(_mwFlashState['600000|min5'].keys);
_mwFlashState['res']={k1,k2,k3};
""")
        assert st["res"] == {"k1": ["ma5"], "k2": ["ma5"], "k3": []}, st["res"]

    def test_period_ma_lines_for_min30():
        """min30 格画的是 series.mas（p0..p4），不是日线横线：突破最近一条同样闪。"""
        st = _run_js("""
mwPeriod='min30';
const n=3;
const s={ohlc:[[10,10.0,9.9,10.1],[10.0,10.8,9.9,10.9]],
         mas:[[10.5,10.5,10.5],[11.0,11.0,11.0],[11.5,11.5,11.5]],volume:[1,1],amount:[1,1]};
let it={code:'600000',dma:null,quote:{price:10.8}};
_mwFlashUpdate(it, s);
""")
        keys = list(st["600000|min30"]["keys"].keys())
        assert keys == ["p0"], keys
