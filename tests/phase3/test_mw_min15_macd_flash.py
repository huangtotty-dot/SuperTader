# -*- coding: utf-8 -*-
"""多窗口看盘：15 分钟图 + MACD 最新柱为正时持续闪烁（2026-12-16 owner）。

① 15 分钟档：后端 `_MW_PERIODS` 加 min15；腾讯原生 m15（`_fetch_min_bars_tencent` 加 15min→m15）；
   前端按钮 `mwPermin15` / `MW_PERIOD_LABEL`；与 5/10 分同口径（短周期显示日线 MA 参考线、
   不画分钟级均线、买卖点归桶用 15 分钟、日线 MA 突破闪烁也适用）。
② MACD 柱：最新一根 hist > 0 ⇒ 该柱随 `_mwFlashPhase` 亮/暗交替闪烁（450ms），翻负即停；
   与既有「均线突破闪烁」共用 `_mwFlashTick` 定时器。

运行：python -m pytest tests/phase3/test_mw_min15_macd_flash.py -q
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
_GUI = (_ROOT / "gui.py").read_text(encoding="utf-8")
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


def test_min15_backend_wiring():
    assert '_MW_PERIODS = ("min5", "min10", "min15", "min30", "min60", "min120", "day", "week")' in _GUI
    assert '"15min": "m15"' in _GUI
    assert '"min15": "15min"' in _GUI
    assert 'if _p in ("min5", "min10", "min15")' in _GUI, "15 分同 5/10 分：下发日线 MA 参考线"
    assert 'if (df is None or getattr(df, "empty", True)) and period == "min15":' in _GUI


def test_min15_frontend_wiring():
    assert 'id="mwPermin15"' in _HTML and "mwSetPeriod('min15')" in _HTML
    assert 'min15: "15分"' in _JS
    assert '["min5", "min10", "min15", "min30", "min60", "min120", "day", "week"].forEach' in _JS
    assert '_p === "min5" || _p === "min10" || _p === "min15"' in _JS
    assert 'mwPeriod === "min5" || mwPeriod === "min10" || mwPeriod === "min15"' in _JS
    assert 'min15: 15' in _JS
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS


def test_macd_flash_wiring():
    assert 'id: "mw_macd_hist"' in _JS
    assert "const _macdPos = isFinite(_histLast) && _histLast > 0;" in _JS
    assert "macd: { pos: _macdPos, idx: _hist.length - 1, data: _histSer }" in _JS
    assert "macdOn" in _JS and "c.macdPos" in _JS
    assert '"|mp:" + _macdPosSig' in _JS


def _run_flash_js(body: str):
    js = ("let mwPeriod='min15';\nlet _mwFlashState={};\nlet _mwFlashPhase=false;\n"
          "let _mwFlashTimer=null;\nlet _mwFlashCells={};\n"
          + _extract_fn("_mwFlashLines") + "\n"
          + _extract_fn("_mwFlashUpdate") + "\n"
          + _extract_fn("_mwFlashTick") + "\n"
          + _extract_fn("_mwFlashEnsureTimer") + "\n"
          + body + "\nprocess.stdout.write(JSON.stringify(global.__res__||{}));")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "t.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([NODE, str(fp)], timeout=30)
    return json.loads(out.decode("utf-8"))


def test_min15_daily_ma_breakout_flashes():
    if not NODE:
        return
    r = _run_flash_js("""
const s={ohlc:[[10,10.2,9.9,10.3],[10.2,10.7,10.1,10.8]],volume:[1,1],amount:[1,1]};
const it={code:'600000',dma:{ma5:10.6,ma13:11.0,ma21:11.5},quote:{price:10.7}};
_mwFlashUpdate(it, s);
global.__res__={keys:Object.keys(_mwFlashState['600000|min15'].keys)};
""")
    assert r.get("keys") == ["ma5"], r


def test_macd_positive_last_bar_blinks_and_stops_timer():
    if not NODE:
        return
    r = _run_flash_js("""
const opts=[], iv=[], clr=[];
global.setInterval=(fn,ms)=>{iv.push(ms);return 77;};
global.clearInterval=(id)=>{clr.push(id); _mwFlashTimer=null;};
_mwFlashCells[0]={inst:{setOption:(o)=>opts.push(o)}, stateKey:'s|min15',
  macdPos:true, macdIdx:1,
  macdData:[{value:-1,itemStyle:{color:'#ffffff'}},{value:2,itemStyle:{color:'#ff3d3d'}}]};
_mwFlashEnsureTimer();
const timerAfterEnsure=_mwFlashTimer;
_mwFlashTick();       // phase false -> true（亮）
_mwFlashTick();       // phase true -> false（暗）
const a=opts[0]&&opts[0].series&&opts[0].series[0];
const b=opts[1]&&opts[1].series&&opts[1].series[0];
// 翻负：macdPos=false 且无均线闪烁 ⇒ 定时器停止
_mwFlashCells[0].macdPos=false;
_mwFlashEnsureTimer();
global.__res__={iv,clr,timerAfterEnsure,timerAfterStop:_mwFlashTimer,
  id:a&&a.id, firstColor:a&&a.data[0].itemStyle.color,
  onColor:a&&a.data[1].itemStyle.color, onOpacity:a&&a.data[1].itemStyle.opacity,
  onBorder:a&&a.data[1].itemStyle.borderColor, onBlur:a&&a.data[1].itemStyle.shadowBlur,
  offColor:b&&b.data[1].itemStyle.color, offOpacity:b&&b.data[1].itemStyle.opacity};
""")
    assert r["iv"] == [350], r
    assert r["timerAfterEnsure"] == 77, r
    assert r["timerAfterStop"] is None and r["clr"] == [77], r
    assert r["id"] == "mw_macd_hist", r
    assert r["firstColor"] == "#ffffff", "负柱不能被改样式"
    assert r["onColor"] == "#ff3b30" and r["onOpacity"] == 1, r
    assert r["onBorder"] == "#ffe600" and r["onBlur"] == 16, "亮相应加亮黄描边+光晕"
    assert r["offColor"] == "#6b1d1a" and r["offOpacity"] == 0.3, r
