# -*- coding: utf-8 -*-
"""指数「市值前 N」名单（core.index_leaders，2026-11-24；2026-12-01 扩 50 只档，全离线）。

owner 口径：每个指数取总市值最大的 N 只，方格显示涨幅；默认 N=10，
上证50 / 创业板50 / 科创50 各取前 50（2026-12-01 owner：「科创50 拓展到 50 支股票」
「增加上证50的50支股票」「增加创业50支股票」）。
  · 宽基（上证/深证/创业板/科创50…）= 对应板块 clist 按 f20 降序前 N；
  · 中证500 = 先取新浪成分表再按总市值排前 10；
  · 中证1000 = 全量成分按总市值降序取 **前20 / 中段20 / 末端20**（2026-12-05 owner）；
  · 磁盘按自然日缓存，跨日后台单飞重建；js_api 线程只读缓存。

铁律：全部离线（网络函数一律 monkeypatch），不读真实 t_io 缓存。

运行：python -m pytest tests/phase3/test_index_leaders.py -q
"""
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import core.index_leaders as IL  # noqa: E402

_JS = open(os.path.join(_ROOT, "web", "app.js"), encoding="utf-8").read()


_SINA_HTML = """
<table>
 <tr><td><a href="/corp/go.php/vII_NewestComponent/indexid/000001.phtml">上证指数</a>
     <a href="/corp/go.php/vII_NewestComponent/indexid/399001.phtml">深证成指</a></td></tr>
 <tr><td><a href="http://finance.sina.com.cn/realstock/company/sh688981/nc.shtml">中芯国际</a></td></tr>
 <tr><td><a href="http://finance.sina.com.cn/realstock/company/sh688825/nc.shtml">长鑫科技</a></td></tr>
 <tr><td><a href="http://finance.sina.com.cn/realstock/company/sh688981/nc.shtml">中芯国际</a></td></tr>
 <tr><td><a href="http://finance.sina.com.cn/realstock/company/sh000300/nc.shtml">沪深300成份</a></td></tr>
</table>
"""


class TestParse:
    def test_剔除指数自身链接与重复(self):
        rows = IL.parse_sina_components(_SINA_HTML)
        codes = [c for _m, c, _n in rows]
        assert codes == ["688981", "688825"], f"应只剩两只真实成分，实际 {codes}"

    def test_剔除名称像指数的行(self):
        html = ('<a href="/x/sh000300/">沪深300成份</a>'
                '<a href="/x/sz399001/">深证成指</a>'
                '<a href="/x/sz300750/">宁德时代</a>')
        rows = IL.parse_sina_components(html)
        assert [c for _m, c, _n in rows] == ["300750"]


class _FakeGma:
    """假 GM：成分表带 market_value_total（亿元）+ 名称表。"""

    def __init__(self, rows):
        self.rows = rows

    def stk_get_index_constituents(self, sym):
        import pandas as pd
        return pd.DataFrame([
            {"index": sym, "symbol": f"SHSE.{c}", "trade_date": "2026-11-24",
             "market_value_total": cap, "market_value_circ": cap, "weight": 0.0}
            for c, cap in self.rows])

    def get_instruments(self, syms, fields=None):
        return [{"symbol": s, "sec_name": "名" + s.split(".")[-1]} for s in syms]


class TestBuild:
    def test_50只档位与指数符号(self):
        """2026-12-01 owner：科创50/上证50/创业板50 各 50 只，其余仍前 10。"""
        for name in ("科创50", "上证50", "创业板50"):
            assert IL._n_for(name) == 50, name
            assert name in IL._ORDER, f"{name} 没进方格顺序"
        for name in ("上证指数", "深证成指", "创业板指", "中证500"):
            assert IL._n_for(name) == IL._N, name
        assert IL._CSI1000_SEG == 20, "中证1000 三段各 20 只"
        syms = dict(IL._GM_INDICES)
        assert syms["上证50"] == "SHSE.000016"
        assert syms["创业板50"] == "SZSE.399673"

    def test_gm主源_按各指数档位取前N(self, monkeypatch):
        # GM 给 60 只且乱序 ⇒ 必须自己按市值降序截到各指数档位（10 / 50）
        rows = [(f"6{i:05d}", float(i)) for i in range(60)]
        monkeypatch.setattr(IL, "_gma", lambda: _FakeGma(rows[::-1]))
        monkeypatch.setattr(IL, "_gm_top", lambda sym, n=IL._N: IL._norm(
            [{"code": c, "name": "名" + c, "mktcap": cap * 1e8} for c, cap in rows[::-1]], n))
        monkeypatch.setattr(IL, "_last_closes", lambda code, spans=(0, 5): {})   # 不读真实日线缓存
        items = IL._build()
        for name in IL._ORDER:
            assert name in items, f"缺 {name}"
            if name == "中证1000":            # 2026-12-05：前20/中段20/末端20 三段
                rows = items[name]
                segs = [r.get("seg") for r in rows]
                for seg in ("前20", "中段20", "末端20"):
                    assert segs.count(seg) == 20, (seg, segs.count(seg))
                    caps = [r["mktcap"] for r in rows if r["seg"] == seg]
                    assert caps == sorted(caps, reverse=True), f"{seg} 必须按市值降序"
                assert rows[0]["code"] == "600059", "市值最大的应排第一"
                continue
            assert len(items[name]) == IL._n_for(name), name
            caps = [r["mktcap"] for r in items[name]]
            assert caps == sorted(caps, reverse=True), "必须按市值降序"
            assert items[name][0]["code"] == "600059", "市值最大的应排第一"

    def test_gm取数_解析符号与名称(self, monkeypatch):
        rows = [("688981", 10411.9), ("688256", 5752.8), ("688041", 3811.1)]
        monkeypatch.setattr(IL, "_gma", lambda: _FakeGma(rows))
        got = IL._gm_top("SHSE.000688", n=2)
        assert [r["code"] for r in got] == ["688981", "688256"]
        assert got[0]["name"] == "名688981"
        assert abs(got[0]["mktcap"] - 10411.9e8) < 1, "亿元 → 元"

    def test_gm挂掉_走兜底(self, monkeypatch):
        def boom(sym, n=IL._N):
            raise RuntimeError("gm down")
        monkeypatch.setattr(IL, "_gm_top", boom)
        monkeypatch.setattr(IL, "_em_top_multi", lambda fss, n=IL._N: [
            {"code": "601398", "name": "工商银行", "mktcap": 3.2e12}])
        monkeypatch.setattr(IL, "_csi_top", lambda idx, n=IL._N: [
            {"code": "688146" + idx[-1], "name": "C" + idx, "mktcap": 9e10}])
        monkeypatch.setattr(IL, "_last_closes", lambda code, spans=(0, 5): {})   # 不读真实日线缓存
        items = IL._build()
        assert items["上证指数"][0]["code"] == "601398"
        assert items["上证50"][0]["code"] == "601398", "新增的 50 只档也要有兜底"
        assert items["创业板50"][0]["code"] == "601398"
        assert items["中证500"][0]["code"].startswith("688146")


class TestFrontendMarketCap:
    """2026-12-01 owner：「要显示股票最新的市值」「再加上5日涨幅」
    ——每行「名称 + 总市值 + 5日涨幅 + 当日涨幅」。"""

    def test_行里显示最新市值(self):
        assert "function _ilMcHtml(q, r)" in _JS
        # 实时快照优先（腾讯 f45 总市值），与猎手表同一渲染函数
        assert "hunterMktcapHtml(q)" in _JS
        assert '<span class="il-mc">' in _JS
        # 行情没到时用名单构建值顶上（GM/东财是元 ⇒ /1e8 转亿元），不留空
        seg = _JS.split("function _ilMcHtml")[1][:800]
        assert "raw / 1e8" in seg
        assert "名单构建时的总市值" in seg

    def test_5日涨幅用实时价算(self):
        assert "function _ilChg5(q, r)" in _JS
        assert "${_ilChg5(q, r)}" in _JS
        seg = _JS.split("function _ilChg5")[1][:900]
        assert "px / c5 - 1" in seg, "5日涨幅 = 最新价 / 5个交易日前收盘 − 1"
        assert "r.c0" in seg, "实时价未到的首帧用最近收盘兜底"
        assert "5个交易日前收盘" in seg


class TestFiveDayBasis:
    """2026-12-01 owner：「再加上5日涨幅」——名单带 c0/c5 基准收盘，前端用实时价算。

    c0 = 最近**已完成**日收盘（今天那根剔除），c5 = 5 个交易日前的收盘。
    """

    def test_排除今天且取5个交易日前收盘(self, monkeypatch):
        import core.chart_cache as cc
        monkeypatch.setattr(cc, "natural_gap_days", lambda d, now=None: 0)
        dates = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25",
                 "2026-11-26", "2026-11-27", "2026-12-01"]      # 末行 = 今天
        closes = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 99.0]
        out = IL._base_closes(dates, closes, "2026-12-01")
        assert out["c0"] == 15.0, "c0 必须是最近已完成日收盘（今天那根不算）"
        assert out["c5"] == 10.0, "c5 = 5 个交易日前的收盘"

    def test_停牌或缓存太旧判无(self, monkeypatch):
        import core.chart_cache as cc
        monkeypatch.setattr(cc, "natural_gap_days", lambda d, now=None: 40)
        assert IL._base_closes(["2026-01-05"], [10.0], "2026-12-01") == {}

    def test_样本不足不给c5(self, monkeypatch):
        import core.chart_cache as cc
        monkeypatch.setattr(cc, "natural_gap_days", lambda d, now=None: 0)
        out = IL._base_closes(["2026-11-27", "2026-11-28"], [10.0, 11.0], "2026-12-01")
        assert out == {"c0": 11.0}


class TestCache:
    def _patch_disk(self, monkeypatch, tmp_path, payload):
        fp = tmp_path / "index_leaders.json"
        if payload is not None:
            fp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr(IL, "_CACHE_FP", str(fp))
        monkeypatch.setattr(IL, "_state", {"data": None, "ts": 0.0, "running": False})
        return fp

    def test_无缓存_返回pending并踢后台(self, monkeypatch, tmp_path):
        self._patch_disk(monkeypatch, tmp_path, None)
        kicked = []
        monkeypatch.setattr(IL, "_kick_build", lambda: kicked.append(1))
        r = IL.get_cached(86400)
        assert r["pending"] is True and r["items"] == {}
        assert kicked == [1], "无档必须踢一次后台重建"

    def test_当日缓存_立返且不重建(self, monkeypatch, tmp_path):
        today = IL._today()
        items = {name: [{"code": "600000", "name": "占位", "mktcap": 1e12}]
                 for name in IL._ORDER}                 # 完整档（六指数齐全）才算"当日缓存"
        self._patch_disk(monkeypatch, tmp_path,
                         {"date": today, "schema": IL._SCHEMA,
                          "built_at": "10:00:00", "items": items})
        kicked = []
        monkeypatch.setattr(IL, "_kick_build", lambda: kicked.append(1))
        r = IL.get_cached(86400)
        assert r["pending"] is False
        assert list(r["items"].keys()) == list(IL._ORDER), "顺序按 _ORDER 固定"
        assert kicked == [], "当日档不该重建"

    def test_跨日缓存_先回旧档再后台重建(self, monkeypatch, tmp_path):
        items = {"科创50": [{"code": "688825", "name": "长鑫科技", "mktcap": 2.4e12}]}
        self._patch_disk(monkeypatch, tmp_path,
                         {"date": "19990101", "schema": IL._SCHEMA,
                          "built_at": "10:00:00", "items": items})
        kicked = []
        monkeypatch.setattr(IL, "_kick_build", lambda: kicked.append(1))
        r = IL.get_cached(86400)
        assert r["pending"] is False, "有旧档 ⇒ 不显示 pending"
        assert r["items"], "旧档照常下发（SWR）"
        assert kicked == [1], "跨日必须踢后台重建"

    def test_旧schema档判废_显示准备中(self, monkeypatch, tmp_path):
        """旧档名字可能来自 gbk 误读（乱码）⇒ 不可信：当无缓存 + 后台重建。"""
        items = {"科创50": [{"code": "688981", "name": "涓�鑺�鍥介檯", "mktcap": 1e12}]}
        self._patch_disk(monkeypatch, tmp_path,
                         {"date": IL._today(), "built_at": "10:00:00", "items": items})
        kicked = []
        monkeypatch.setattr(IL, "_kick_build", lambda: kicked.append(1))
        r = IL.get_cached(86400)
        assert r["pending"] is True and r["items"] == {}
        assert kicked == [1]
