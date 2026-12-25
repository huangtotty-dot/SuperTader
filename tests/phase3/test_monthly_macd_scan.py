# -*- coding: utf-8 -*-
"""月线 MACD 柱子翻红 → 自动标紫（全池轮巡，2026-12-17 owner：「增加一个月线MACD轮询」）。

与周线轮巡同一套判据，只把周期换成自然月（含当月未走完的 last close）：
  ① monthly_macd_hist/state/match 与 weekly 同 EMA(12,26,9) 口径，数据不足 35 月 → None；
  ② `_monthly_closes_from_rows` 按自然月取最后一个收盘（含当月）；
  ③ start/monthly_macd_status 后台线程跑、只加不删（人工/周线标记不动，只刷新 monthly_macd 自身）；
  ④ 前端顶栏有「月线MACD轮巡」按钮 + 口径下拉，完成后重拉关注表。

运行：python -m pytest -q tests/phase3/test_monthly_macd_scan.py
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

JS = (Path(_ROOT) / "web" / "app.js").read_text(encoding="utf-8")
HTML = (Path(_ROOT) / "web" / "index.html").read_text(encoding="utf-8")

_DECLINE = [10 - 0.05 * i for i in range(60)]
_BOUNCE = _DECLINE + [round(_DECLINE[-1] * 1.001, 4)]


class TestMonthlyMacdCriterion(unittest.TestCase):
    def setUp(self):
        import gui
        self.g = gui

    def test_一直绿不算(self):
        self.assertFalse(self.g.monthly_macd_turned_red(_DECLINE))

    def test_最后一个月翻红才算(self):
        self.assertTrue(self.g.monthly_macd_turned_red(_BOUNCE))

    def test_早已红不算(self):
        self.assertFalse(self.g.monthly_macd_turned_red(_DECLINE + [11, 12.5, 14.5]))

    def test_数据不足返回None(self):
        self.assertIsNone(self.g.monthly_macd_turned_red([1, 2, 3]))

    def test_月线取每月最后收盘(self):
        rows = []
        # 2026-10 月两根 + 2026-11 月三根
        dates = ["2026-10-29", "2026-10-30", "2026-11-02", "2026-11-16", "2026-11-30"]
        closes = [10.0, 10.4, 10.5, 10.7, 10.9]
        for d, c in zip(dates, closes):
            rows.append({"date": d, "close": c})
        m = self.g._monthly_closes_from_rows(rows)
        self.assertEqual(m, [10.4, 10.9], "每月应取该月最后一个收盘（含当月未走完）")

    def test_状态与近N月口径(self):
        flip_3m = _BOUNCE + [_BOUNCE[-1]] * 3
        late = _BOUNCE + [_BOUNCE[-1]] * 5
        st = self.g.monthly_macd_state(flip_3m)
        self.assertTrue(st["red"] and not st["flip"])
        self.assertEqual(st["flip_bars_ago"], 3)
        self.assertTrue(self.g.monthly_macd_match_state(st, "recent"))
        self.assertFalse(self.g.monthly_macd_match_state(self.g.monthly_macd_state(late), "recent"))
        self.assertTrue(self.g.monthly_macd_match_state(self.g.monthly_macd_state(late), "recent8"))
        self.assertTrue(self.g.monthly_macd_match_state(st, "red"))
        self.assertFalse(self.g.monthly_macd_match(flip_3m, "flip"))


class TestMonthlyScanApi(unittest.TestCase):
    def setUp(self):
        import gui
        self.tg = gui
        self.td = tempfile.TemporaryDirectory()
        self._orig_fp = gui._FOCUS_FP
        self._orig_mm = gui._MM_STATE_FP
        self._orig_wm = gui._WM_STATE_FP
        gui._FOCUS_FP = Path(self.td.name) / "focus_stocks.json"
        gui._MM_STATE_FP = Path(self.td.name) / "monthly_macd_scan.json"
        # 本类有一项会调用周线轮巡；其状态文件也必须脱离生产树。
        gui._WM_STATE_FP = Path(self.td.name) / "weekly_macd_scan.json"
        gui._MM_LAST = {}
        gui._WM_LAST = {}
        with gui._WM_LOCK:
            gui._WM_SCAN.update({"running": False, "done": 0, "total": 0,
                                 "hits": [], "matched": [], "error": "",
                                 "started_at": None, "finished_at": None})
        with gui._MM_LOCK:
            gui._MM_SCAN.update({"running": False, "done": 0, "total": 0,
                                 "hits": [], "matched": [], "error": "",
                                 "started_at": None, "finished_at": None})
        self.api = gui.Api()

    def tearDown(self):
        self.tg._FOCUS_FP = self._orig_fp
        self.tg._MM_STATE_FP = self._orig_mm
        self.tg._WM_STATE_FP = self._orig_wm
        with self.tg._WM_LOCK:
            self.tg._WM_SCAN.update({"running": False})
        with self.tg._MM_LOCK:
            self.tg._MM_SCAN.update({"running": False})

    def _wait(self, timeout=15.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.api.monthly_macd_status()
            if not st.get("running"):
                return st
            time.sleep(0.05)
        raise AssertionError("月线轮巡超时未结束")

    def test_命中写紫且不覆盖人工(self):
        self.api.toggle_focus("600362")
        with mock.patch.object(self.tg, "monthly_macd_match_state",
                               side_effect=lambda st, mode="red", recent_months=4: True):
            r = self.api.start_monthly_macd_scan(codes=["301079", "600362"])
            self.assertTrue(r.get("started"))
            st = self._wait()
        self.assertFalse(st.get("error"))
        self.assertEqual(st.get("hits"), ["301079"])
        codes = self.api.load_focus_codes()["codes"]
        self.assertIn("301079", codes)
        saved = json.loads(self.tg._FOCUS_FP.read_text(encoding="utf-8"))
        self.assertTrue(str(saved["codes"]["301079"].get("src", "")).startswith("monthly_macd"))
        self.assertEqual(saved["codes"]["600362"].get("src", "manual"), "manual")
        # 人工主标不动，但月线命中要另挂 monthly 嵌套标（前端画 🌙）
        self.assertTrue(str(saved["codes"]["600362"].get("monthly", {}).get("src", "")).startswith("monthly_macd"))
        items = self.api.load_focus_codes()["items"]
        self.assertTrue(str(items["600362"].get("monthly", {}).get("src", "")).startswith("monthly_macd"))

    def test_轮巡结果落盘(self):
        with mock.patch.object(self.tg, "monthly_macd_match_state",
                               side_effect=lambda st, mode="red", recent_months=4: True):
            self.api.start_monthly_macd_scan(codes=["301079"])
            st = self._wait()
        fp = self.tg._MM_STATE_FP
        self.assertTrue(fp.exists())
        saved = json.loads(fp.read_text(encoding="utf-8"))
        self.assertEqual(saved.get("hits"), ["301079"])
        self.assertTrue(saved.get("finished_at"))
        self.assertEqual(st.get("last", {}).get("hits"), ["301079"])

    def test_不覆盖周线自动标记(self):
        # 模拟周线轮巡已经标过 603028：月线命中不能把它的 ago/src 改成月线口径
        self.tg._FOCUS_FP.write_text(json.dumps({"codes": {
            "603028": {"at": "2026-12-01 10:00:00", "src": "weekly_macd:recent8", "ago": 6}}}),
            encoding="utf-8")
        with mock.patch.object(self.tg, "monthly_macd_match_state",
                               side_effect=lambda st, mode="red", recent_months=4: True):
            self.api.start_monthly_macd_scan(codes=["603028"])
            self._wait()
        saved = json.loads(self.tg._FOCUS_FP.read_text(encoding="utf-8"))
        self.assertEqual(saved["codes"]["603028"]["src"], "weekly_macd:recent8")
        self.assertEqual(saved["codes"]["603028"]["ago"], 6)
        self.assertTrue(str(saved["codes"]["603028"].get("monthly", {}).get("src", "")).startswith("monthly_macd"),
                        "周线主标保留的同时要挂月线 logo 数据")

    def test_周线轮巡把月线主标升级为周线并保留月标(self):
        # 先只有月线主标；之后周线也命中 ⇒ 主标升周线（紫★），月线降为 monthly 嵌套
        self.tg._FOCUS_FP.write_text(json.dumps({"codes": {
            "603028": {"at": "2026-12-10 10:00:00", "src": "monthly_macd:recent8", "ago": 3}}}),
            encoding="utf-8")
        with mock.patch.object(self.tg, "weekly_macd_match_state",
                               side_effect=lambda st, mode="red", recent_weeks=4: True):
            self.api.start_weekly_macd_scan(codes=["603028"])
            t0 = time.time()
            while time.time() - t0 < 15:
                if not self.api.weekly_macd_status().get("running"):
                    break
                time.sleep(0.05)
        saved = json.loads(self.tg._FOCUS_FP.read_text(encoding="utf-8"))
        e = saved["codes"]["603028"]
        self.assertTrue(str(e.get("src", "")).startswith("weekly_macd:"))
        self.assertTrue(str(e.get("monthly", {}).get("src", "")).startswith("monthly_macd:"))
        self.assertEqual(e.get("monthly", {}).get("ago"), 3)


class TestMonthlyFrontend(unittest.TestCase):
    def test_顶栏按钮与下拉(self):
        self.assertIn('id="mmScanMode"', HTML)
        self.assertIn("本月刚翻红", HTML)
        self.assertIn("近8月翻红", HTML)
        self.assertIn('id="mmScanBtn"', HTML)
        self.assertIn("runMonthlyMacdScan()", HTML)

    def test_前端轮询与完成刷新(self):
        self.assertIn("async function runMonthlyMacdScan()", JS)
        self.assertIn("async function loadMonthlyMacdLastStatus(", JS)
        self.assertIn('apiCall("start_monthly_macd_scan", null, mode)', JS)
        self.assertIn('apiCall("monthly_macd_status")', JS)
        self.assertIn("loadMonthlyMacdLastStatus(payload.monthly_macd_status);", JS)
        i = JS.index("async function runMonthlyMacdScan()")
        seg = JS[i:i + 2800]
        self.assertIn("await loadFocusCodes()", seg, "完成后必须重拉关注表（星标变紫）")
        self.assertIn("月线MACD轮巡中", seg)

    def test_提示按来源区分周月(self):
        i = JS.index("function focusTip(")
        seg = JS[i:i + 500]
        self.assertIn("monthly_macd", seg)
        self.assertIn("月线", seg)

    def test_月线logo与周线星标区分(self):
        css = (Path(_ROOT) / "web" / "style.css").read_text(encoding="utf-8")
        self.assertIn(".focus-moon-badge", css)
        self.assertIn(".focus-star.focus-moon", css)
        self.assertIn("function focusMonthlyBand(", JS)
        self.assertIn("function _focusMoonBadge(", JS)
        self.assertIn("data-moon-code", JS)
        self.assertIn("🌙", JS)

    def test_月线logo渲染烟测_node(self):
        import shutil, subprocess
        node = shutil.which("node")
        if not node:
            return
        fns = ["esc", "focusBand", "focusColor", "focusTip", "_focusMonthlyPrimary",
               "_focusMonthlyInfo", "focusMonthlyBand", "focusMonthlyTip", "_focusMoonBadge",
               "focusStarHtml"]
        body = []
        for n in fns:
            i = JS.index(f"function {n}(")
            depth = 0
            for j in range(i, len(JS)):
                if JS[j] == "{":
                    depth += 1
                elif JS[j] == "}":
                    depth -= 1
                    if depth == 0:
                        body.append(JS[i:j + 1]); break
        js = (
            "let FOCUS_SET=new Set(), FOCUS_META={};\n"
            + "\n".join(body) + "\n"
            "FOCUS_SET.add('603028'); FOCUS_META['603028']={src:'weekly_macd:recent8',ago:6};\n"
            "const hW=focusStarHtml('603028');\n"
            "FOCUS_META['603028']={src:'monthly_macd:recent8',ago:8};\n"
            "const hM=focusStarHtml('603028');\n"
            "FOCUS_META['603028']={src:'weekly_macd:recent8',ago:6,"
            "monthly:{src:'monthly_macd:flip',ago:0}};\n"
            "const hB=focusStarHtml('603028');\n"
            "process.stdout.write(JSON.stringify({hW,hM,hB}));"
        )
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "t.js"
            fp.write_text(js, encoding="utf-8")
            out = subprocess.check_output([node, str(fp)], timeout=30)
        r = json.loads(out.decode("utf-8"))
        self.assertIn("★", r["hW"]) and "focus-ago" in r["hW"] and "focus-moon" not in r["hW"]
        self.assertIn("focus-moon", r["hM"]) and "🌙" in r["hM"] and "★" not in r["hM"]
        self.assertIn("#164e63", r["hM"], "月线 8 个月用最深青色")
        self.assertIn("★", r["hB"])
        self.assertIn("focus-moon-badge", r["hB"]) and "🌙" in r["hB"]
        self.assertIn("data-moon-code", r["hB"])
        self.assertIn("#6d28d9", r["hB"].split("focus-moon-badge")[0], "周线星标仍用紫色")
        self.assertIn("#0891b2", r["hB"], "本月刚翻红月标用最浅青")

    def test_后端挂进_load_day(self):
        gui_src = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('("monthly_macd_status", self.monthly_macd_status)', gui_src)
        self.assertIn("def start_monthly_macd_scan(self, codes=None, mode=\"red\")", gui_src)
        self.assertIn("def monthly_macd_status(self)", gui_src)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestBeaconMonthlyLogo(unittest.TestCase):
    """2026-12-17 owner：「市场风向中的个股打上上面两个logo」——周线紫★ + 月线青🌙。"""

    def test_后端风向标enrich带月线状态(self):
        gui_src = (Path(_ROOT) / "gui.py").read_text(encoding="utf-8")
        self.assertIn('"mm": _mm_state_of_code(c)', gui_src)
        import gui
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(gui, "_MACD_STATE_FP", Path(td) / "macd_states.json"), \
                mock.patch.object(gui, "_MACD_STATE_MEM", {}), \
                mock.patch.object(gui, "_MACD_STATE_META",
                                  {"loaded": False, "dirty": 0, "last_save": 0.0}):
            st = gui._mm_state_of_code("603028")
            self.assertIsInstance(st, dict)
            self.assertIn("red", st)
            self.assertEqual(st, gui._mm_state_of_code("603028"), "应按文件指纹记忆")
            self.assertIsNone(gui._mm_state_of_code("999999"))

    def test_前端风向标画两个logo(self):
        css = (Path(_ROOT) / "web" / "style.css").read_text(encoding="utf-8")
        self.assertIn("function _macdLogoBadges(", JS)
        self.assertIn("const _mm = s.mm || null;", JS)
        self.assertIn("wm-logo", JS)
        self.assertIn("focusMonthlyBand(a)", JS)
        self.assertIn("focus-moon-badge", JS)
        self.assertIn("🌙", JS)
        self.assertIn(".wm-logo", css)
        i = JS.index("function _macdLogoBadges(")
        helper = JS[i:i + 1600]
        self.assertIn("★", helper)
        self.assertIn("🌙", helper)
        j = JS.index("function beaconRowHtml(")
        seg = JS[j:j + 5000]
        self.assertIn("const _wm = s.wm || null;", seg)
        self.assertIn("const _mm = s.mm || null;", seg)
        self.assertIn("_macdLogoBadges(_wm, _mm, true)", seg)

    def test_指数方格个股也带两个logo(self):
        css = (Path(_ROOT) / "web" / "style.css").read_text(encoding="utf-8")
        i = JS.index("function _idxLeaderGridHtml(")
        seg = JS[i:i + 5000]
        self.assertIn("const _mk = _macdLogoBadges(r.wm || null, r.mm || null, false);", seg)
        self.assertIn('<span class="il-nm">${_mk}', seg)
        self.assertIn(".idx-leader-grid .il-nm .wm-logo", css)
        self.assertIn(".idx-leader-grid .il-nm .focus-moon-badge", css)
        self.assertIn("_idxLeadersMarkN", JS)
        self.assertIn("if (d && d.marks_pending)", JS)
        self.assertIn("_IL_MARKS", (Path(_ROOT) / "gui.py").read_text(encoding="utf-8"))
        self.assertIn("_il_marks_kick", (Path(_ROOT) / "gui.py").read_text(encoding="utf-8"))

    def test_load_index_leaders_行带wm_mm(self):
        import gui
        import core.index_leaders as il
        orig_marks = (dict(gui._IL_MARKS.get("data") or {}), gui._IL_MARKS.get("ts"))
        orig_get = il.get_cached
        try:
            gui._IL_MARKS["data"] = {"601398": {
                "wm": {"red": True, "flip": False, "flip_bars_ago": 6},
                "mm": {"red": True, "flip": False, "flip_bars_ago": 3}}}
            gui._IL_MARKS["ts"] = time.time()
            il.get_cached = lambda ttl=86400.0: {
                "date": "20261217", "built_at": "09:00:00", "pending": False,
                "items": {"上证指数": [{"code": "601398", "name": "工商银行", "mktcap": 1e12}]}}
            pay = gui.Api().load_index_leaders()
        finally:
            il.get_cached = orig_get
            gui._IL_MARKS["data"] = orig_marks[0]
            gui._IL_MARKS["ts"] = orig_marks[1]
        row = pay["items"]["上证指数"][0]
        self.assertTrue(row["wm"]["red"])
        self.assertEqual(row["wm"]["flip_bars_ago"], 6)
        self.assertTrue(row["mm"]["red"])
        self.assertEqual(row["mm"]["flip_bars_ago"], 3)
        self.assertFalse(pay.get("marks_pending"))


class TestSharedMacdStateCache(unittest.TestCase):
    """2026-12-17 GUI 启动崩溃修复：周/月线状态共享磁盘缓存，命中时不重读日线 JSON。"""

    def test_磁盘命中不再解析日线文件(self, tmp_path=None):
        import tempfile
        from pathlib import Path
        from unittest import mock
        import gui
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        daily = root / "t_io" / "cache" / "daily_kline"
        daily.mkdir(parents=True)
        # 故意写非法 JSON：若真的去解析就会失败返回 None；磁盘缓存命中应直接回值
        f = daily / "601398.json"
        f.write_text("NOT-JSON", encoding="utf-8")
        st = f.stat()
        cache_fp = root / "t_io" / "cache" / "macd_states.json"
        cache_fp.write_text(json.dumps({"601398": {
            "mt": st.st_mtime_ns, "sz": st.st_size,
            "wm": {"red": True, "flip": False, "flip_bars_ago": 3},
            "mm": {"red": True, "flip": False, "flip_bars_ago": 8}}}), encoding="utf-8")
        with mock.patch.object(gui, "BASE", root),              mock.patch.object(gui, "_MACD_STATE_FP", cache_fp),              mock.patch.object(gui, "_MACD_STATE_MEM", {}),              mock.patch.object(gui, "_MACD_STATE_META", {"loaded": False, "dirty": 0, "last_save": 0.0}):
            self.assertTrue(gui._wm_state_of_code("601398")["red"])
            self.assertEqual(gui._mm_state_of_code("601398")["flip_bars_ago"], 8)
            self.assertEqual(gui._wm_state_of_code("601398")["flip_bars_ago"], 3)
            self.assertIsNone(gui._wm_state_of_code("999999"))
