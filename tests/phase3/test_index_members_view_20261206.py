# -*- coding: utf-8 -*-
"""指数全成分查看（2026-12-06 owner）。

owner：「盘中实时增加中证1000和中证A500，增加一个按钮，如果点击后可以查看所有的
成分股以及涨幅和市值」。

契约：
  · 指数板新增 中证A500 卡片（core.board_index.GUI_INDEX_BOARD，sh000510 腾讯可用）；
  · 新端点 `load_index_members(name)`：名单 = core.index_membership（本地档），
    行情 = QuoteBus 共享快照（铁律③）；**实算在后台单飞线程**（铁律②：js_api 零网络），
    SWR：无值回 pending、有旧值立返并标 stale；
  · 服务周期 15s，前端弹窗打开期间 10s 轮询 ⇒ TTL > 周期（已在 _TTL_REGISTRY 登记）；
  · 前端：指数卡上的「成分股」按钮 → openIndexMembers() 弹窗表格（涨幅/总市值排序、
    点行看 K 线）；中证A500/中证1000 必须在按钮名单里。
"""
import os
import re
import sys
import unittest
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_GUI = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
_JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")


class TestIndexMembersBackend(unittest.TestCase):
    def test_中证A500在指数板(self):
        from core.board_index import GUI_INDEX_BOARD
        it = [x for x in GUI_INDEX_BOARD if x["name"] == "中证A500"]
        self.assertEqual(1, len(it))
        self.assertEqual("sh000510", it[0]["symbol"])

    def test_端点存在且白名单含两只(self):
        i = _GUI.index("_IDX_MEMBER_NAMES = (")
        body = _GUI[i:i + 400]
        self.assertIn("中证A500", body)
        self.assertIn("中证1000", body)
        self.assertIn("中证2000", body)

    def test_js_api零网络_行情走QuoteBus(self):
        """铁律②：调用线程不许出网；实算在 _idx_members_bg 后台线程里。"""
        i = _GUI.index("def load_index_members")
        body = _GUI[i:i + 2600]
        for bad in ("urlopen(", "requests.get(", "requests.post(", "pooled_get(",
                    "TencentProvider("):
            self.assertNotIn(bad, body, f"load_index_members 不许出网：{bad}")
        j = _GUI.index("def _idx_members_bg")
        bg = _GUI[j:j + 2200]
        self.assertIn("from core.market_data.quote_bus import get_quotes", bg)
        self.assertIn("members_of(name)", bg)
        self.assertIn('threading.Thread(target=self._idx_members_bg', body)

    def test_SWR语义(self):
        i = _GUI.index("def load_index_members")
        body = _GUI[i:i + 2600]
        self.assertIn('"pending": True', body)   # 无值不阻塞
        self.assertIn('out["stale"] =', body)    # 旧值立返并标 stale


class TestIndexMembersFrontend(unittest.TestCase):
    def test_按钮与弹窗(self):
        self.assertIn('onclick="event.stopPropagation();openIndexMembers(', _JS)
        self.assertIn('m.id = "idxMembersModal"', _JS)
        self.assertIn("function openIndexMembers(", _JS)
        self.assertIn("function closeIndexMembers(", _JS)
        # 按钮名单必须覆盖 owner 点名的两只
        i = _JS.index("const _IM_NAMES")
        block = _JS[i:i + 240]
        self.assertIn("中证A500", block)
        self.assertIn("中证1000", block)
        self.assertIn("中证2000", block)

    def test_涨幅市值两列都在(self):
        self.assertIn('data-im-sort="chg"', _JS)
        self.assertIn('data-im-sort="mktcap"', _JS)
        self.assertIn("r.change_pct", _JS)
        self.assertIn("r.mktcap", _JS)

    def test_轮询常量先于loadIndices声明(self):
        """防 TDZ：模板里引用 _IM_NAMES，常量必须在 loadIndices 之前。"""
        self.assertLess(_JS.index("const _IM_NAMES"), _JS.index("async function loadIndices"))

    def test_服务周期登记(self):
        g = (Path(_ROOT) / "tests" / "phase3" / "test_architecture_guards.py").read_text(encoding="utf-8")
        self.assertIn('endpoint="load_index_members"', g)
        m = re.search(r"INDEX_MEMBERS_POLL_MS\s*=\s*(\d+)", _JS)
        self.assertTrue(m)
        self.assertEqual(10000, int(m.group(1)))


if __name__ == "__main__":
    unittest.main()
