# -*- coding: utf-8 -*-
"""个股联动排序口径守卫（2026-12-06 升级）。

口径：排序分 = 0.5·z(120 日秩相关) + 0.5·z(剥离全市场等权收益后的残差秩相关)。
证据：`scripts/experiment/linkage_refine2_20261206.py` / `linkage_refine3_20261206.py`
（11 时点 × 120 目标、K=25 分块 bootstrap：残差相关 +0.029、原始相关 +0.009、
共同概念/行业命中 20.0%→21.6%；门控版与无门控完全相同 ⇒ 不加门控）。

本文件守三件事：
  1. 排序分确实是「秩相关 + 残差」的混合物（防止有人把它改回纯 corr 而没人发现）；
  2. 秩变换是**向量化且赋值方向正确**——2026-12-06 第一版把 `_r[argsort(argsort)] = arange`
     写反，联动列表直接乱序（昆药集团排进铜业前几名），而单测当时全绿；
  3. t_io 矩阵档在时做一次端到端冒烟（铜/银行），档不存在则跳过（派生物不入 git）。
"""
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import gui  # noqa: E402

GUI_SRC = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
MAT = Path(_ROOT) / "t_io" / "cache" / "linkage_matrix.npz"


class TestLinkageRanking(unittest.TestCase):
    def test_合成分写死且两项都在(self):
        i = GUI_SRC.index("def load_linked_stocks")
        body = GUI_SRC[i:i + 12000]
        self.assertIn("0.5 * _z(rank_corr) + 0.5 * _z(resid_rank_corr)", body)
        self.assertIn("Wres = W - np.nanmean(W, axis=1, keepdims=True)", body)
        self.assertIn("resid_corr", body, "面板要展示与排序同源的残差相关")

    def test_秩变换向量化且方向正确(self):
        """秩=argsort(argsort(x))；写成 _r[argsort(argsort)]=arange 会静默乱序。"""
        i = GUI_SRC.index("def _rank_z(X)")
        body = GUI_SRC[i:i + 900]
        self.assertIn("np.argsort(np.argsort(", body)
        self.assertNotIn("_r[np.argsort(", body, "秩赋值方向写反过（2026-12-06 事故）")

    def test_端到端冒烟_链内票排前(self):
        if not MAT.exists():
            self.skipTest("联动物理档不存在（派生物，不入 git）")
        api = gui.Api()
        # 冒烟只验真实矩阵的排序结果；陈旧矩阵重建由联动调度专项测试覆盖。
        with mock.patch.object(api, "_kick_link_matrix_build", return_value=None):
            d = api.load_linked_stocks("600362", 120, 10)
            self.assertTrue(d.get("available"), d.get("error"))
            top = [r["name"] for r in d["rows"][:5]]
            self.assertTrue(any(n in top for n in ("云南铜业", "铜陵有色", "北方铜业")),
                            f"江西铜业 top5 应含铜业链内票：{top}")
            self.assertGreaterEqual(d["rows"][0]["corr"], 0.7)
            d2 = api.load_linked_stocks("601398", 120, 10)
        top2 = [r["name"] for r in d2["rows"][:5]]
        self.assertTrue(sum(1 for n in top2 if "银行" in n) >= 3,
                        f"工商银行 top5 应大部分是银行：{top2}")

    def test_前端展示残差列与版本串(self):
        app = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("r.corr_resid", app)
        idx = (Path(_ROOT) / "web" / "index.html").read_text(encoding="utf-8")
        # 资源版本串契约：index.html 引用的 app.js?v= 必须与 app.js 的 app_boot_ 对齐；
        # 不硬编码某个日期串（缓存破坏机制由引用 + 启动标记双向校验）。
        m = re.search(r'app\.js\?v=([0-9A-Za-z]+)', idx)
        self.assertTrue(m, "index.html 缺少 app.js?v= 缓存版本引用")
        self.assertIn(f"app_boot_{m.group(1)}", app,
                      "app.js 的 app_boot_ 版本必须与 index.html 对齐")


if __name__ == "__main__":
    unittest.main()
