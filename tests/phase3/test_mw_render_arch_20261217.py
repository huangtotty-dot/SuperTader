# -*- coding: utf-8 -*-
"""多窗口看盘 · 架构级渲染优化（2026-12-17）。

实测（CDP）：
  · 单张 ECharts full setOption 26~37ms（16 series × 96 根 + 5 grid）；一帧里 3~6 张
    同步重画 = 96~180ms 长任务，拖慢拖动/缩放/十字光标；
  · 旧「均线突破闪烁」每 350ms 对格子 setOption（和已修掉的 MACD 闪烁同款 CPU 坑）；
  · `await _mwRefreshBoxes()` 把每 10s 的额外桥往返叠进主帧；
  · `_mw_compute` 里 pandas wilder_rsi 占 48ms/只 的 ~46ms 且持 GIL。

修法：
  1. mwTick 只做取数+价格 DOM；chart setOption 入队 `_mwPendingRender`，requestIdleCallback
     一次一格（最新帧覆盖旧帧），pointerdown/wheel/touch 交互期间暂停，结束后补画；
  2. MA 突破闪烁 2026-12-17 按 owner 要求整体取消（仅保留 MACD 正柱 CSS 闪烁）；
  3. 画框刷新 fire-and-forget，不阻塞主帧；
  4. wilder_rsi 改 numpy 递推（与 pandas ewm 逐位等价，~0.3ms/档）。
"""
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_CSS = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")
_IND = (_ROOT / "analysis" / "indicators.py").read_text(encoding="utf-8")


def test_mwtick_uses_idle_render_queue_and_interaction_pause():
    assert "const _mwPendingRender = {};" in _JS
    assert "function _mwScheduleRenderDrain(" in _JS
    assert "requestIdleCallback(_run, { timeout: 160 })" in _JS
    assert "function _mwRenderCell(" in _JS
    assert '_mwPendingRender[i] = { gen: _mwRenderGen, code: it.code, period: mwPeriod,' in _JS
    assert "function _mwBindInteractWatch(" in _JS
    assert 'el.addEventListener("pointerdown", _mwNotePointerDown, opt);' in _JS
    assert "performance.now() < _mwInteractUntil" in _JS
    assert "function _mwCancelPendingRenders(" in _JS
    # 旧实现把整段 ECharts 渲染内联在 mwTick 的 items.forEach 里
    i = _JS.index("async function mwTick()")
    tick = _JS[i:]
    assert "inst.setOption(" not in tick
    assert "_mwPendingRender[i] = { gen: _mwRenderGen" in tick
    # 画框刷新不再阻塞主帧
    assert "await _mwRefreshBoxes();          // 画框：10s 节流" not in tick


def test_ma_flash_removed_macd_pulse_kept():
    # 2026-12-17 owner：「取消多窗口看盘中的均线闪烁 太闪眼了」
    assert "_mwMaOverlayPlace" not in _JS
    assert "_mwFlashUpdate" not in _JS
    assert "_mwFlashState" not in _JS
    assert ".mw-ma-flash" not in _CSS
    assert "setInterval(_mwFlashTick" not in _JS
    # MACD 正柱 CSS 高亮框保留
    assert "function _mwMacdPulsePlace(" in _JS
    assert ".mw-macd-pulse" in _CSS


def test_wilder_rsi_fast_numpy_implementation():
    i = _IND.index("def wilder_rsi(")
    j = _IND.index("\n    return pd.Series(", i)
    seg = _IND[i:j]
    # 跳过 docstring，只看函数体
    body = seg[seg.index('"""', seg.index('"""') + 3) + 3:]
    assert ".clip(" not in body and ".ewm(" not in body, "RSI 不许退回 pandas clip/ewm（多窗口主线程 GIL 热点）"
    assert "def _ewm_adj_false(" in body and "np.errstate" in body


def test_multiwin_stock_modal_not_hidden():
    """2026-12-17 owner：多窗口双击/点击股票名无法弹 K 线图 —— 根因是 mw-winmode
    把 body 下除 #multiWatchWin 外的节点全部 display:none，#stockModal 也被藏了。"""
    assert "body.mw-winmode > *:not(#multiWatchWin):not(#stockModal)" in _CSS
    assert 'onclick="mwOpenChart(${i})"' in _JS
    assert "function mwOpenChart(" in _JS
    assert 'id="stockModal"' in (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert "if (chartModalOpen) return;" in _JS
    assert "if (typeof _mwKickTick === \"function\") _mwKickTick();" in _JS


def test_gui_eval_js_serializer_installed():
    """2026-12-17 GUI 卡死：pywebview evaluate_js 并发 Invoke/GIL 死锁 → 全局锁 + 超时熔断。"""
    g = (_ROOT / "gui.py").read_text(encoding="utf-8")
    assert "def _install_webview_eval_serializer()" in g
    assert "_install_webview_eval_serializer()" in g
    i = g.index("def _install_webview_eval_serializer()")
    j = g.index("def _load_json(" if False else "\n\n# 建仓推送的", i)
    seg = g[i:j]
    assert "_ec.EdgeChrome.evaluate_js = _eval_serialized" in seg
    assert "semaphore.acquire(timeout=_WAIT_S)" in seg
    assert '_state["fail_until"]' in seg
    assert "webview.start(gui=\"edgechromium\", debug=debug)" in g

def test_3x3_grid_boosts_kline_area_and_switches_immediately():
    """2026-12-23 owner：「9宫格 K 线显示太小」——3×3 用紧凑配比放大主图，
    切布局立即改 grid（不重建 series）。"""
    assert "function _mwGridHeights()" in _JS
    i = _JS.index("function _mwGridHeights()")
    seg = _JS[i:i + 420]
    assert 'mwLayout === "3x3"' in seg
    assert '[[1.5, "50%"], ["53%", "17%"], ["71.5%", "9%"], ["82%", "10.5%"]]' in seg
    assert "function _mwApplyGridHeights()" in _JS
    assert "_mwApplyGridHeights();" in _JS

def test_duplicate_code_cells_receive_same_frame():
    """2026-12-23 截图：同一代码(002261)占两格时旧 `mwCodes.indexOf` 只更新第一格。"""
    assert "const i = mwCodes.indexOf(it.code)" not in _JS
    assert "const _idxByCode = {};" in _JS
    assert 'const _idxs = _idxByCode[it.code] || [];' in _JS
    assert "_idxs.forEach(i => {" in _JS
    assert "_idxs.every(i => mwSeriesData[i] && mwSig[i])" in _JS
