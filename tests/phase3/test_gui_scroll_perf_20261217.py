# -*- coding: utf-8 -*-
"""2026-12-17 GUI 手动盘滚动卡顿优化（防回归）。

实测根因（thread_cpu/psutil/日志）：
  1) 多窗口 MACD 正柱闪烁每 350ms 对 9 张 ECharts full setOption ⇒ 渲染进程独吃约 0.7~1 核；
  2) 指数方格每 10s 重拼 500+ 行 HTML、每 15s 整格重建；风向标/OB/MA5 覆盖写相同 innerHTML；
  3) 盘中实时每 10s 拉一次 load_turnover_history（桥往返 1~2.7s）；
  4) 指数方格/风向标 load_quotes_for 419 只同步逐只算 _ma5_streak_info（GUI 单核被烧）；
  5) 滚动容器背景 background-attachment: fixed 每帧整屏重绘。
"""
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")
_GUI = (_ROOT / "gui.py").read_text(encoding="utf-8")


def test_macd_flash_is_css_overlay_not_timer_setoption():
    css = _CSS
    assert ".mw-macd-pulse" in css and "@keyframes mwMacdPulse" in css
    assert "function _mwMacdPulsePlace(" in _JS
    assert "function _mwMacdPulsePlaceAll(" in _JS
    assert "if (_macdPos && i === _hist.length - 1)" in _JS, "底层柱必须画暗红，暗相才真暗"
    # 均线闪烁已取消（owner：太闪眼）；MACD 闪烁也不再走任何 350ms setOption 定时器
    assert "_mwFlashTick" not in _JS and "_mwFlashEnsureTimer" not in _JS
    assert ".mw-ma-flash" not in css


def test_index_leaders_quote_update_in_place():
    assert "function _applyIdxLeaderQuotesDom(" in _JS
    assert 'data-ilcode="' in _JS
    assert 'il-c5-slot' in _JS and 'il-pct-slot' in _JS
    assert ".idx-leader-grid .il-c5-slot" in _CSS
    # TTL 命中不得重拼整格 HTML
    i = _JS.index("async function loadIndexLeaders(")
    blk = _JS[i:i + 900]
    assert "if (!force && _idxLeaders.data && now - _idxLeaders.ts < _IDX_LEADERS_TTL_MS) return;" in blk
    i = _JS.index("async function _loadIdxLeaderQuotes(")
    blk = _JS[i:i + 800]
    assert "if (!force && now - _idxQ.last < IDX_Q_TTL_MS) return;" in blk
    # 轻量报价：指数方格/风向标不计算站上5日线天数
    assert 'apiCall("load_quotes_for", codes, null, false)' in _JS


def test_backend_quotes_for_light_mode():
    assert "def load_quotes_for(self, codes, date=None, with_ma5=True):" in _GUI
    i = _GUI.index("def load_quotes_for(")
    blk = _GUI[i:i + 9000]
    assert "if with_ma5:" in blk
    assert '# 轻量模式：不需要站上5日线天数' in blk


def test_turnover_history_client_cache_and_pb_and_quote_overlays():
    assert "_turnoverHistCache" in _JS
    assert "load_turnover_history" in _JS
    # 历史缓存命中路径不得再每 10s 无条件打接口
    i = _JS.index("async function drawTurnoverHist(")
    blk = _JS[i:i + 2600]
    assert "_turnoverHistCache.key === _thKey" in blk
    assert "30000 : 300000" in blk
    assert "function _applyQuotesToPBDom(" in _JS
    assert 'data-pbpx=' in _JS and 'data-pbmc=' in _JS
    # 相同内容不写 innerHTML（价/市值/MA5 徽章）
    assert "if (td.innerHTML !== _h) td.innerHTML = _h;" in _JS
    assert "if (badge.innerHTML !== _h) badge.innerHTML = _h;" in _JS
    assert "if (td.innerHTML !== html) td.innerHTML = html;" in _JS


def test_scroll_container_no_fixed_bg():
    assert "background-attachment: fixed;" not in _CSS


def test_no_nested_scroll_container_on_signals():
    # CDP 实测：唯一内嵌滚动器 #sectorCycleBody(max-height:320;overflow:auto) 让整页
    # 滚动每帧 100~600ms（PaintArtifactCompositor::Update/Layerize 581ms）；移除后降到 ~21ms/帧。
    assert '<div id="sectorCycleBody" style="max-height:320px;overflow:auto"></div>' not in _HTML
    assert '<div id="sectorCycleBody"></div>' in _HTML


def test_scroll_priority_scheduler_and_persistent_live_shell():
    assert "function _initScrollPerf(" in _JS
    assert "_initScrollPerf();" in _JS
    assert "function _deferHeavy(" in _JS
    assert '_deferHeavy("live", () => renderLive(live, isToday))' in _JS
    assert 'if (_isScrolling()) { _deferHeavy("pb"' in _JS
    # liveBody 壳常驻：ECharts 容器节点不再每 10s detach/重建
    assert 'data-live-shell="1"' in _JS
    assert 'id="liveTrendCards"' in _JS
    assert 'id="liveTitleSpan"' in _JS
    i = _JS.index("function renderLive(")
    seg = _JS[i:i + 3500]
    assert '_keepNode("turnoverHistChart")' not in seg
    assert '_keepNode("turnoverDeltaChart")' not in seg
    # 风向标重渲染保留指数方格节点（不重建 500+ 行）
    j = _JS.index("function renderMarketBeacon(")
    seg2 = _JS[j:j + 9000]
    assert '_keepNode("indexLeadGrid")' in seg2
    assert '_putBackNode("indexLeaderSlot"' in seg2
