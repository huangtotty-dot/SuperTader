# -*- coding: utf-8 -*-
"""建仓符合度 60s TTL 缓存（2026-12-02 CPU 优化）。

原缓存键含日线文件 mtime_ns，盘中当日 forming bar 每次回写都让整批票失效 ⇒ 猎手/风向标
反复重算。本测试钉住：同一票/日/regime 在 60s 内即使文件 mtime 变了也复用旧结果；
清掉 TTL 缓存后才会按新数据重算。

运行：python -m pytest tests/phase3/test_hunter_conformance_ttl.py -q
"""
import json
import os
import sys
from datetime import date, timedelta

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402


def _rows(n=90, close0=10.0, step=0.1):
    d0 = date(2026, 1, 1)
    out = []
    c = close0
    for i in range(n):
        c = close0 + step * i
        out.append({"date": str(d0 + timedelta(days=i)),
                    "open": c, "high": c * 1.01, "low": c * 0.99,
                    "close": c, "volume": 1_000_000})
    return out


def _write(fp, rows):
    fp.write_text(json.dumps({"rows": rows}, ensure_ascii=False), encoding="utf-8")


def test_ttl_reuses_within_60s_then_recomputes(monkeypatch, tmp_path):
    monkeypatch.setattr(gui, "_DAILY_KLINE_DIR", tmp_path)
    gui._HUNTER_CONF_CACHE.clear()
    gui._HUNTER_CONF_TTL_CACHE.clear()
    code, api = "600000", gui.Api()

    rows1 = _rows(close0=10.0)
    _write(tmp_path / f"{code}.json", rows1)
    day = rows1[-1]["date"]
    r1 = api._hunter_build_conformance([code], day)
    assert code in r1 and r1[code].get("price") is not None
    p1 = r1[code]["price"]

    # 文件 mtime 变（模拟盘中 forming bar 回写）+ 价格翻倍
    rows2 = _rows(close0=20.0)
    _write(tmp_path / f"{code}.json", rows2)
    r2 = api._hunter_build_conformance([code], day)
    assert r2[code]["price"] == p1, "60s 内应命中 TTL，不因 mtime 变化重算"

    # 清掉 TTL 层 ⇒ 才按新文件重算
    gui._HUNTER_CONF_TTL_CACHE.clear()
    gui._HUNTER_CONF_CACHE.clear()
    r3 = api._hunter_build_conformance([code], day)
    assert r3[code]["price"] != p1, "清缓存后必须按新数据重算"
    assert abs(float(r3[code]["price"]) - float(rows2[-1]["close"])) < 1e-6
