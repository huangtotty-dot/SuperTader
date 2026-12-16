# -*- coding: utf-8 -*-
"""文件指纹驱动的面板刷新（2026-11-02 owner；2026-12-02 概览页删除后收敛）。

owner：「每次更新的时候要把图表分析中的信息都更新掉」。
守：后端 `state_revision` 指纹搭在 `load_day` 与 `poll_live_bundle` 里回来（不额外加桥往返）；
前端 `_applyStateRev` 只在指纹变化时重拉交割单台账相关面板。
"""
import os
import sys
import unittest
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
PY = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")


class TestStateRevision(unittest.TestCase):
    def test_后端把指纹搭进两个载荷(self):
        self.assertIn("def state_revision", PY)
        self.assertIn('"state_revision": self.state_revision(),', PY, "load_day 部分载荷路径")
        self.assertIn('out["state_revision"] = self.state_revision()', PY, "load_day 完整路径")
        self.assertIn('"state_rev": lambda: self.state_revision()', PY,
                      "10s poll_live_bundle 顺带带回，零额外桥往返")

    def test_前端按指纹重拉面板(self):
        self.assertIn("function _applyStateRev", JS)
        i = JS.index("function _applyStateRev")
        seg = JS[i:i + 2800]
        self.assertIn("loadTradeHistory(true)", seg)
        self.assertIn('ch("ledger")', seg)
        # 2026-12-16：持仓文件变了（上传持仓图对账）也必须重拉台账 + 持仓股表：
        # 券商口径 pos_qty/pos_cost 与「回本需涨」都依赖 holdings_manual
        self.assertIn('if (ch("ledger") || ch("holdings"))', seg)
        self.assertIn('if (ch("holdings"))', seg)
        self.assertIn("loadOBAnalysis()", seg)
        # 两个入口都要喂指纹：load_day 路径只记基线（它自己会重拉），实时 bundle 路径按变化触发
        self.assertIn("_applyStateRev(payload.state_revision, true)", JS)
        self.assertIn('_applyStateRev(_ok("state_rev"))', JS)

    def test_持仓股缓存按holdings指纹失效(self):
        """持仓股表后端缓存不能等 45s TTL：holdings_manual 变了要立刻作废重算。"""
        self.assertIn("_hsig = _file_sig(HOLDINGS_MANUAL)", PY)
        self.assertIn("_ob_cache_hsig", PY)
        self.assertIn("_stale_keep", PY)

    def test_刷新按钮也重拉图表分析(self):
        i = JS.index("async function loadAndRender")
        seg = JS[i:i + 2600]
        self.assertIn("loadTradeHistory(!silent)", seg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
