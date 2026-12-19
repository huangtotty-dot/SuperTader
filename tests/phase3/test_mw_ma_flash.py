# -*- coding: utf-8 -*-
"""多窗口看盘 · 均线闪烁已取消（2026-12-17 owner：「太闪眼了」）。

历史：2026-12-16 曾对「上方最近一条均线被突破」做连续闪烁（日线 MA 横线 / 本周期 MA
曲线），2026-12-17 owner 明确要求取消多窗口均线闪烁 —— 状态、定时器、CSS 叠层全部删除；
均线恢复常亮 1.5px 显示。MACD 最新正柱闪烁保留不动。
"""
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
_CSS = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")


def test_ma_flashing_removed():
    for token in ("_mwFlashState", "_mwFlashPhase", "_mwFlashTimer", "_mwFlashUpdate",
                  "_mwFlashLines", "_mwFlashTick", "_mwFlashEnsureTimer",
                  "_mwMaOverlayPlace", "_mwMaOverlayPlaceAll", "_flKeys", "_flOn"):
        assert token not in _JS, f"均线闪烁残留：{token}"
    assert ".mw-ma-flash" not in _CSS
    assert "setInterval(_mwFlashTick" not in _JS


def test_ma_lines_still_drawn_normally():
    assert 'id: "mw_k"' in _JS
    assert 'o.id = "mw_ma" + i;' in _JS
    assert "const _dmaLine = (y, color, txt, lab)" in _JS
    assert "lineStyle: { color, type: \"solid\", width: 1.5, opacity: 1," in _JS
    assert "function _mwOption(s, dma, levels, trades, zoom, code" in _JS


def test_macd_pulse_kept_and_version_aligned():
    assert "function _mwMacdPulsePlace(" in _JS
    assert 'className = "mw-macd-pulse"' in _JS
    assert ".mw-macd-pulse" in _CSS
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS, "app.js 版本串必须与 index.html 对齐"
