# -*- coding: utf-8 -*-
"""市场风向标提速守卫（2026-12-06）。

背景：加「沪深300 全成分卡」后行数 330→1075，两处退化把 js_api 打穿前端 20s 超时
（owner 截图：「后端 load_market_beacon 超时 20000ms（投递层积压）」）：
  1. 骨架 `_daily_stats` 逐只解析 1600 个日线 JSON ≈ 22s（冷启动）；
  2. 组包在 js_api 线程上逐只批算 tags/站上5日线 ≈ 9s。

修法（本文件守的契约）：
  · 骨架优先读 `stock_hunter/data/market_{day}.csv`（一次读全市场），日线 JSON 只作兜底；
  · 组包挪到后台线程（`_beacon_pack` + "beacon-pack" 单飞），`load_market_beacon` 只读缓存。
"""
import os
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

GUI_SRC = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
APP_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")


class TestBeaconSpeed(unittest.TestCase):
    def _fn_body(self, name, span=14000):
        """只截到**下一个方法定义**为止，别把后面 `_beacon_pack` 的实现也算进来。"""
        i = GUI_SRC.index(f"def {name}(")
        seg = GUI_SRC[i:i + span]
        _nxt = seg.find("\n    def ", 10)
        return seg[: _nxt if _nxt > 0 else len(seg)]

    def test_骨架优先读市场快照csv(self):
        body = self._fn_body("_beacon_skeleton", 24000)
        self.assertIn('f"market_{_day}.csv"', body)
        self.assertIn("_day_stats", body)
        self.assertIn("_day_stats.get(code)", body, "日线 JSON 兜底前必须先查 CSV 表")

    def test_组包在后台线程(self):
        body = self._fn_body("load_market_beacon", 16000)
        # 逐只字段拼装（組包主体）不许留在 js_api 线程上；只允许「踢 SWR」式的空调用
        self.assertNotIn('m["structure"] =', body, "组包循环必须挪到 _beacon_pack")
        self.assertNotIn("_tags_map =", body, "组包循环必须挪到 _beacon_pack")
        self.assertIn('name="beacon-pack"', body)
        self.assertIn("self._beacon_pack(", body)

    def test_后台组包函数存在且做逐只字段(self):
        body = self._fn_body("_beacon_pack", 4000)
        for key in ("load_stock_tags_batch(all_codes, offline=True,",
                    "include_streak=False",
                    "self._pb_struct_get(m[\"code\"])",
                    "self._m30_verdict_pb(m[\"code\"])"):
            self.assertIn(key, body)

    def test_指纹命中仍走缓存(self):
        body = self._fn_body("load_market_beacon", 16000)
        self.assertIn('_BEACON_PKG.get("ver") == ver', body)
        self.assertIn("unchanged", body)


if __name__ == "__main__":
    unittest.main()
