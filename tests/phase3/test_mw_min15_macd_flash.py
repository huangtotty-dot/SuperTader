# -*- coding: utf-8 -*-
"""多窗口看盘：15 分钟图 + MACD 最新柱为正时持续闪烁（2026-12-16 owner）。

① 15 分钟档：后端 `_MW_PERIODS` 加 min15；腾讯原生 m15（`_fetch_min_bars_tencent` 加 15min→m15）；
   前端按钮 `mwPermin15` / `MW_PERIOD_LABEL`；与 5/10 分同口径（短周期显示日线 MA 参考线、
   不画分钟级均线、买卖点归桶用 15 分钟）。
② MACD 柱：最新一根 hist > 0 ⇒ 画布上方叠一个 CSS 高亮框（`.mw-macd-pulse`，
   opacity 350ms 亮/暗交替，合成器执行），翻负即隐藏；不再每 350ms 对 9 张 ECharts
   full setOption（2026-12-17：实测独占一个渲染进程核，拖慢主界面滚动）。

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
    assert 'mwPeriod === "min5" || mwPeriod === "min10" || mwPeriod === "min15"' in _JS
    assert 'min15: 15' in _JS
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS


def test_macd_flash_wiring():
    assert 'id: "mw_macd_hist"' in _JS
    assert "const _macdPos = isFinite(_histLast) && _histLast > 0;" in _JS
    assert "macd: { pos: _macdPos, idx: _hist.length - 1, val: _histLast, data: _histSer }" in _JS
    assert "function _mwMacdPulsePlace(" in _JS
    assert 'className = "mw-macd-pulse"' in _JS
    assert "_mwMaOverlayPlace" not in _JS, "均线闪烁已按 owner 要求取消"
    assert '"|mp:" + _macdPosSig' in _JS
    css = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")
    assert ".mw-macd-pulse" in css and "@keyframes mwMacdPulse" in css


def _run_flash_js(body: str):
    js = ("let _mwFlashCells={};\n"
          + _extract_fn("_mwMacdPulseNode") + "\n"
          + _extract_fn("_mwMacdPulsePlace") + "\n"
          + _extract_fn("_mwMacdPulsePlaceAll") + "\n"
          + body + "\nprocess.stdout.write(JSON.stringify(global.__res__||{}));")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "t.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([NODE, str(fp)], timeout=30)
    return json.loads(out.decode("utf-8"))


def test_macd_positive_last_bar_uses_css_pulse_overlay():
    if not NODE:
        return
    r = _run_flash_js("""
const created=[], opts=[];
global.document={createElement:()=>{const e={className:'',style:{setProperty(){}},isConnected:false}; created.push(e); return e;}};
const dom={querySelector:()=>null, appendChild:(el)=>{el.isConnected=true;}};
const inst={getDom:()=>dom, setOption:(o)=>opts.push(o), convertToPixel:(a,v)=>{
  if(a.xAxisIndex===2) return v===1?252:250;
  if(a.yAxisIndex===2) return v===0?300:(v>0?280:310);
  return 0;
}};
const c={inst, stateKey:'s|min15', macdPos:true, macdIdx:1, macdVal:2};
_mwMacdPulsePlace(0,c);
const el=created[0];
const on={cls:el.className, disp:el.style.display, left:el.style.left, top:el.style.top,
          w:el.style.width, h:el.style.height};
c.macdPos=false;
_mwMacdPulsePlace(0,c);
const off={disp:el.style.display};
global.__res__={on,off,opts:opts.length};
""")
    assert r["on"]["cls"] == "mw-macd-pulse", r
    assert r["on"]["disp"] == "block", r
    assert r["on"]["left"] == "250px" and r["on"]["top"] == "280px", r
    assert r["on"]["w"] == "4px" and r["on"]["h"] == "20px", r
    assert r["off"]["disp"] == "none", r
    assert r["opts"] == 0, "MACD 闪烁不得走 ECharts setOption"
