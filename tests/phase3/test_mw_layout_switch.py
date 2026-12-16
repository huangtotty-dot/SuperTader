# -*- coding: utf-8 -*-
"""多窗口看盘切布局（2×2 / 3×3 / 3×2）提速（2026-12-16 owner）。

原实现：每次切布局都 `_mwBuildCells()` —— dispose 全部 9 个 ECharts 再重建、清空全部图与签名，
并把在飞的 `mwTick()` 挡掉（等下一拍 4s+）；同时后端 `_MW_SEM=2` 让 9 格首帧排 5 波。
现实现：
  ① DOM 始终建满 9 格；切布局只改 CSS 类 + 显示/隐藏多余格（旧图与数据保留）+ resize + `_mwKickTick()`；
  ② 任何格子 warming ⇒ 600ms 后快补拍（最多 20 次），不等 4s 轮询；
  ③ 后端 `_MW_SEM` 2→4。

运行：python -m pytest tests/phase3/test_mw_layout_switch.py -q
"""
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
_GUI = (_ROOT / "gui.py").read_text(encoding="utf-8")


def _mw_set_layout_body() -> str:
    i = _JS.index("function mwSetLayout(")
    j = _JS.index("\n}", i)
    return _JS[i:j]


def test_layout_switch_no_rebuild():
    body = _mw_set_layout_body()
    assert "_mwBuildCells(" not in body, "切布局不应再重建格子（会销毁全部图并清空数据）"
    assert "_mwApplyLayoutVisible()" in body
    assert "_mwKickTick()" in body, "切布局要立即补一拍（busy 时 400ms 重试）"
    assert "function _mwApplyLayoutVisible(" in _JS
    assert 'host.querySelectorAll(".mw-cell")' in _JS


def test_build_cells_always_9_and_hide():
    assert "const _cellCodes = Array.from({ length: MW_N }" in _JS
    assert "_mwApplyLayoutVisible();" in _JS


def test_warming_fast_retry():
    assert "_mwNeedWarm" in _JS
    assert "if (it.warming || it.ok === false) _mwNeedWarm = true;" in _JS
    assert "_mwWarmTimer = setTimeout(" in _JS
    # 600ms 快补拍，且带上限
    assert "}, 600);" in _JS
    assert "_mwWarmCount < 20" in _JS


def test_backend_semaphore_4():
    assert "_MW_SEM = threading.BoundedSemaphore(4)" in _GUI
    assert "_MW_SEM = threading.BoundedSemaphore(2)" not in _GUI


def test_version_aligned():
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS
