# -*- coding: utf-8 -*-
"""K线成交额副图 y 轴单位回归（2026-12-29 修复：量能刻度显示 57333514亿 / 柱子压成线）。

根因：`_applyYFit()` 用原始 `period.amount`（元）设副图 y 轴 max，而 series 画的是
`amount / 1e8`（亿），yAxis formatter 又按「亿」显示 ⇒ 轴范围放大约 1e8 倍。
本测试静态钉住：副图拟合与轴刻度都必须和 series 同口径（amount/1e8，且长度对齐）。
"""
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")


def _func_body(name: str) -> str:
    m = re.search(r"function\s+" + name + r"\s*\([^)]*\)\s*\{", _JS)
    assert m, f"app.js 找不到函数 {name}"
    i = m.end()
    depth = 1
    while i < len(_JS) and depth > 0:
        if _JS[i] == "{":
            depth += 1
        elif _JS[i] == "}":
            depth -= 1
        i += 1
    return _JS[m.start():i]


def test_apply_y_fit_uses_amount_yi_unit():
    body = _func_body("_applyYFit")
    assert "raw / 1e8" in body, "量能副图 y 轴 max 必须用 amount/1e8（亿）与 series 同口径"
    assert "period.amount.length === _datesLen" in body, "amount 长度需与 dates 对齐才按亿处理"
    assert "period.amount[i]" in body


def test_volume_yaxis_formatter_requires_aligned_amount():
    # 副图 yAxis 的 axisLabel 判断必须与 series 的 _hasAmt 口径一致（长度===dates.length）
    assert "Array.isArray(period.amount) && period.amount.length === period.dates.length" in _JS
    assert '"亿"' in _JS
