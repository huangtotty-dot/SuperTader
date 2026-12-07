# -*- coding: utf-8 -*-
"""多日分时 · A股平均股价 / 全A指数（2026-12-02 owner）。

数据源：
  · sh880003 A股平均股价 = 东财 trends2（secid 47.800005，近 5 天 1min，含今日实时）
    + 通达信本地 sh880003.lc1（更早历史）；
  · sh880008 全A指数 = 同花顺 48_883957（1min ~46 天，502 时退 5min）+ 今日 time/last.js
    + 通达信本地 sh880008.lc1。
本测试全离线（`pooled_get` 打桩），不发任何网络请求。
"""
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

import core.intraday_multi as IM  # noqa: E402


def _jsonp(obj):
    return "cb(" + json.dumps(obj, ensure_ascii=False) + ");"


class TestParseThsLine:
    def test_单位与日期(self):
        obj = {"priceFactor": 1000, "sortYear": [[2026, 3]], "start": "202602010935",
               "dates": "02010935,02010940,02011300",
               "price": "1614000,1615000,1610000",
               "volumn": "1000000,2000000,3000000"}
        out = IM._parse_ths_line(obj)
        assert list(out) == ["2026-02-01"]
        pts = out["2026-02-01"]
        assert pts[0] == [935, 1614000, 100], "价×1000；额 元→万元"
        assert pts[1] == [940, 1615000, 200]
        assert pts[2][0] == 1300

    def test_跳过非交易时段(self):
        obj = {"priceFactor": 1000, "sortYear": [[2026, 2]], "start": "202602010900",
               "dates": "02010900,02010935", "price": "1,2", "volumn": "1,2"}
        out = IM._parse_ths_line(obj)
        assert list(out) == ["2026-02-01"]
        assert len(out["2026-02-01"]) == 1 and out["2026-02-01"][0][0] == 935


class TestEmAvg:
    def setup_method(self):
        IM._em_avg_cache.update({"ts": 0.0, "data": {}})

    def test_trends2解析(self, monkeypatch):
        raw = json.dumps({"data": {"trends": [
            "2026-12-01 09:30,0.00,23.33,23.33,23.20,100,14362635520.00,23.33",
            "2026-12-01 09:31,0.00,23.34,23.40,23.30,200,10000000000.00,23.33",
        ]}})

        def _fake(host, path, *a, **k):
            assert "trends2" in path and "47.800005" in path
            return raw
        monkeypatch.setattr("core.market_data.http_pool.pooled_get", _fake)
        out = IM._from_em_avg(5)
        assert list(out) == ["2026-12-01"]
        pts = out["2026-12-01"]
        assert pts[0] == [930, 23330, 1436264], "价×1000；额 元→万元"
        assert pts[1] == [931, 23340, 1000000]

    def test_失败回旧缓存不抛(self, monkeypatch):
        monkeypatch.setattr("core.market_data.http_pool.pooled_get",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        assert IM._from_em_avg(5) == {}


class TestThsAll:
    def setup_method(self):
        IM._ths_all_cache.update({"ts": 0.0, "data": {}})
        IM._ths_today_cache.update({"ts": 0.0, "date": "", "pts": []})

    def test_今日分时_累计额差分成每分钟(self, monkeypatch):
        import datetime as _dt

        class _D:
            @staticmethod
            def now():
                return _dt.datetime(2026, 12, 2, 10, 0)
        monkeypatch.setattr(IM, "datetime", _D)
        raw = _jsonp({"48_883957": {
            "date": "20261201", "pre": 1631.957,
            "data": ("0930,1622.639,22377569000,16.708,1339306480;"
                     "0931,1623.224,71968688000,16.702,4309559700;")}})
        monkeypatch.setattr("core.market_data.http_pool.pooled_get", lambda *a, **k: raw)
        day, pts = IM._from_ths_all_today()
        assert day == "2026-12-01"
        assert pts[0] == [930, 1622639, 2237757]
        assert pts[1][2] == 4959112, "第二分钟额 = 累计差"

    def test_早盘不把昨日全天当今日(self, monkeypatch):
        """time/last.js 早盘 date 已滚到当天，但 data 仍是昨日 240 点（末点 15:00）。"""
        import datetime as _dt

        class _D:
            @staticmethod
            def now():
                return _dt.datetime(2026, 12, 2, 9, 20)
        monkeypatch.setattr(IM, "datetime", _D)
        data = ";".join(f"{900 + i // 60 * 100 + i % 60:04d},1614.0,1000,0,0"
                        for i in range(240))
        # 直接构造更贴近真实的"末点 1500"
        raw = _jsonp({"48_883957": {"date": "20261202", "pre": 1631.957,
                                    "data": "0930,1614.0,1000,0,0;1500,1614.0,2000,0,0;"}})
        monkeypatch.setattr("core.market_data.http_pool.pooled_get", lambda *a, **k: raw)
        assert IM._from_ths_all_today() == ("", []), "未来时间点 ⇒ 判无今日数据"

    def test_1min失败退5min(self, monkeypatch):
        five = {"priceFactor": 1000, "sortYear": [[2026, 40]], "start": "202602020935",
                "dates": ",".join(f"0202{935 + 5 * i if 935 + 5 * i < 1200 else 1300:04d}"
                                  for i in range(40)),
                "price": ",".join(["1614000"] * 40),
                "volumn": ",".join(["1000000"] * 40)}
        calls = {"n": 0}

        def _fake(host, path, *a, **k):
            calls["n"] += 1
            if "/61/" in path:
                return "<html>502</html>"
            return _jsonp(five)
        monkeypatch.setattr("core.market_data.http_pool.pooled_get", _fake)
        out = IM._from_ths_all(50)
        assert calls["n"] == 2, "先试 1min，再退 5min"
        assert out and list(out) == ["2026-02-02"]


class TestFetchRouting:
    def test_今日tail走专属源(self, monkeypatch):
        monkeypatch.setattr(IM, "_avg_live_today",
                            lambda: ("2026-12-02", [[930, 25330, 100]]))
        monkeypatch.setattr(IM, "_from_ths_all_today",
                            lambda: ("2026-12-02", [[930, 1622639, 100]]))
        d1, p1 = IM._fetch_today("sh880003")
        d2, p2 = IM._fetch_today("sh880008")
        assert d1 == "2026-12-02" and p1[0][1] == 25330
        assert d2 == "2026-12-02" and p2[0][1] == 1622639

    def test_历史走专属合并且剔除今天(self, monkeypatch):
        today = IM._time.strftime("%Y-%m-%d")
        monkeypatch.setattr(IM, "_hist_disk_load", lambda c, d: {})
        monkeypatch.setattr(IM, "_store_load", lambda c: {})
        monkeypatch.setattr(IM, "_from_tdx", lambda c, d: {})
        monkeypatch.setattr(IM, "_from_em_avg",
                            lambda n=5: {"2026-12-01": [[930, 23330, 100]],
                                         today: [[930, 1, 1]]})
        monkeypatch.setattr(IM, "_hist_disk_save", lambda c, d, m: None)
        got, src = IM._fetch_hist("sh880003", 5)
        assert list(got) == ["2026-12-01"], "今天那根不进历史"
        assert src.get("special") == 1


class TestLivePx:
    """2026-12-02：「多日分时支持实时显示」的秒级末点价格。"""

    def test_裸码快照映射回带前缀码(self, monkeypatch):
        import time as _t
        import core.market_data.quote_bus as QB
        monkeypatch.setattr(QB, "get_market_snapshot",
                            lambda codes, chunk_size=600: {"000001": {"price": 3650.0}})
        monkeypatch.setattr("core.market_data.http_pool.pooled_get",
                            lambda *a, **k: _jsonp({"items": {"10": "1624.9"}}))
        monkeypatch.setattr(IM, "_AVG_LIVE", {"pts": {}})
        IM._LIVE.update({"ts": 0.0, "px": {}})
        IM._live_run["run"] = False
        IM._kick_live(["sh000001", "sh880008"])
        for _ in range(40):
            if IM._LIVE["px"].get("sh000001") and IM._LIVE["px"].get("sh880008"):
                break
            _t.sleep(0.05)
        assert IM._LIVE["px"].get("sh000001") == 3650.0, "快照裸码要映射回 sh000001"
        assert IM._LIVE["px"].get("sh880008") == 1624.9, "同花顺 realhead 的 items.10"


class TestTodayFallback:
    def test_腾讯占位时新浪兜底(self, monkeypatch):
        """2026-12-02 实报：其它指数盘中只剩一根占位 ⇒ 新浪 1min 兜底择优。"""
        import datetime as _dt
        import pandas as pd
        import core.market_data.tencent_provider as TP
        import core.market_data.sina_index as SI
        today = _dt.datetime.now().strftime("%Y-%m-%d")
        small = pd.DataFrame({"time": [f"{today} 09:30:00"], "close": [3000.0],
                              "amount": [1e8]})
        big = pd.DataFrame({"time": [f"{today} 09:30:00", f"{today} 09:31:00"],
                            "close": [3000.0, 3001.0], "amount": [1e8, 2e8]})
        monkeypatch.setattr(TP.TencentProvider, "index_minute", lambda self, c: small)
        monkeypatch.setattr(SI, "fetch_index_minutes", lambda *a, **k: big)
        # 隔离后续兜底（mkline/GM 会打网络）
        monkeypatch.setattr(TP, "minute_kline", lambda *a, **k: None)
        monkeypatch.setattr(IM, "_from_gm", lambda c, d=2: {})
        day, pts = IM._fetch_today("sh000001")
        assert day == today and len(pts) == 2
        assert pts[-1][1] == 3001000


class TestAvgLive:
    """A股平均股价自采（2026-12-02）：东财 push2his 盘中风控后，改腾讯全市场快照自算。"""

    def test_等权均价与总成交额(self):
        snaps = {str(i): {"price": 10.0 + i, "amount_wan": 100} for i in range(1200)}
        mean, amt, base = IM._avg_from_snaps(snaps)
        assert abs(mean - (10.0 + 1199 / 2)) < 1e-9
        assert amt == 120000.0
        assert base == 0.0, "没有 pre_close ⇒ 锚定基准为 0（调用方按 1.0 处理）"

    def test_样本不足判失败(self):
        assert IM._avg_from_snaps({str(i): {"price": 10} for i in range(10)}) == (None, 0.0, 0.0)
        assert IM._avg_from_snaps({}) == (None, 0.0, 0.0)

    def test_优先当日有成交的票(self):
        """停牌/退市票快照里是旧价，混入会把均价拉低（实测活跃口径 25.3 vs 全量 23.1）。"""
        snaps = {str(i): {"price": 10.0, "vol_hand": 100, "pre_close": 9.9}
                 for i in range(1500)}
        snaps.update({str(1000 + i): {"price": 100.0, "vol_hand": 0, "pre_close": 99.0}
                      for i in range(500)})
        mean, _, base = IM._avg_from_snaps(snaps)
        assert mean == 10.0, "只用当日有成交的票"
        assert abs(base - 9.9) < 1e-9, "昨收均值用同一批票"
        # 开盘前全 0 成交 ⇒ 退回全部有价票
        pre = {str(i): {"price": 12.0, "vol_hand": 0, "pre_close": 11.5}
               for i in range(1200)}
        assert IM._avg_from_snaps(pre)[0] == 12.0

    def test_锚定历史序列昨收(self, monkeypatch):
        monkeypatch.setattr(IM, "_AVG_ANCHOR", {"date": "", "close": 0.0})
        monkeypatch.setattr(IM, "_from_tdx",
                            lambda c, d=5: {"2026-11-28": [[1455, 25000, 1]],
                                            "2026-12-01": [[1500, 23330, 1]]})
        monkeypatch.setattr(IM, "_store_load", lambda c: {})
        assert IM._avg_prev_hist_close() == 23.33, "取日期最新的历史收盘"


class TestFrontend:
    def test_别名与占位(self):
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for k in ('"A股平均股价": "sh880003"', '"全A指数": "sh880008"',
                  '"880003": "sh880003"', '"880008": "sh880008"'):
            assert k in js, k
        assert "平均股价/全A" in html

    def test_一键叠加与单屏比例(self):
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")
        assert "function imAddOverlayPreset" in js
        assert "function _imPushOverlay" in js
        assert "imAddOverlayPreset('sh880003','A股平均股价')" in html
        assert "imAddOverlayPreset('sh880008','全A指数')" in html
        # 2026-12-02 owner：「调整显示比例 能在一个界面上观察所有」
        assert "#imPanes { flex: 1 1 auto;" in css
        assert ".im-chart { width: 100%; height: auto;" in css
        assert "flex: 1 1 0; min-height: 120px" in css

    def test_默认标的包含平均股价与全A(self):
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        py = (_ROOT / "core" / "intraday_multi.py").read_text(encoding="utf-8")
        assert '["sh880003", "A股平均股价"]' in js
        assert '["sh880008", "全A指数"]' in js
        assert '("sh880003", "A股平均股价")' in py
        assert '("sh880008", "全A指数")' in py
        # 6 张 pane 后主图/量能比例调整，量能仍可读
        assert 'height: "52%"' in js and 'top: "61%", height: "28%"' in js

    def test_days1也带昨日基准(self):
        """2026-12-02 实报：默认 1 天时「与昨日相比的成交额」整段消失。

        原因：只下发 1 天历史，展示的那天没有前一日做基准。后端改为多带一天基准日。
        """
        import time as _t
        code = "sh000001"
        pts = [[930, 1000000, 100], [931, 1001000, 200]]
        old_h, old_t = dict(IM._hist), dict(IM._today)
        try:
            IM._hist[code] = {"ts": _t.time(), "sig": "s1", "want": 5, "src": {},
                              "days": {"2026-11-27": pts, "2026-11-28": pts, "2026-12-01": pts}}
            IM._today[code] = {"ts": _t.time(), "date": "2026-12-02", "pts": pts}
            r = IM.get_cached(1, None, [code], {code: "上证指数"})
            it = r["items"][code]
            assert [h["date"] for h in it["hist"]] == ["2026-11-28", "2026-12-01"]
            assert it["prev_date"] == "2026-12-01"
            assert it["avail_days"] == 1, "基准日不算展示天数"
        finally:
            IM._hist.clear(); IM._hist.update(old_h)
            IM._today.clear(); IM._today.update(old_t)

    def test_tab全屏显示(self):
        """2026-12-02 owner：「换成 tab，点击不同 tab 查看不同指数，全屏显示一只」。"""
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (_ROOT / "web" / "style.css").read_text(encoding="utf-8")
        assert 'id="imTabs"' in html and ".im-tabs {" in css
        assert "function _imRenderTabs" in js and "function imSetTab" in js
        assert "let _imActive" in js
        # 只建当前 tab 的一张 pane
        assert "if (wrap.dataset.sig === _imActive) return;" in js
        assert "wrap.innerHTML = `<div class=\"im-pane\">" in js
        # 叠加线画在当前 tab（不再只画第一格）
        assert "if (_imOverlays.length) {" in js

    def test_实时末点前端替换(self):
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        assert "INTRADAY_POLL_MS = 3000" in js
        assert "const _livePx = Number(it.live_px) || 0;" in js
        assert "_lp[1] = Math.round(_livePx * 1000);" in js

    def test_纵轴点位与涨跌幅双轴(self):
        """2026-12-07 owner：「多日分时还是以具体的价格/点数作为纵坐标，最好把涨幅百分比结合起来」。

        主图回到**点位**（左轴）；右侧再挂一条**涨跌幅%**轴，锚 = 最近一个展示日的昨收
        （当天精确，更早的日子看 tooltip 逐日换算）；0% 实线画在锚点价上。
        """
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        assert 'data: S.px, xAxisIndex: 0' in js, "主图纵轴回到点位"
        assert 'name: "点位"' in js
        assert 'name: "涨跌幅%（按最近一日昨收）"' in js
        assert "const _axisBase" in js and "const _px2pct" in js
        assert "yAxis: +_axisBase.toFixed(2)" in js and 'formatter: "0%"' in js, "0% 实线落在锚点价"
        # 日均线/平滑线随主图回到点位口径（不再换算成 %）
        assert "data: _dm5," in js and "const _pmaPx" in js
        assert "const _pctOfDm" not in js

    def test_默认当日与线条粗细(self):
        js = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
        html = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")
        # 默认只看当日
        assert "let intradayDays = 1;" in js
        assert 'id="imDays1"' in html and "setIntradayDays(1)" in html
        # 白色分时线加强；黄色 30 分平滑线变细、去掉外发光
        assert 'width: 1.6, color: "#f0f6fc"' in js
        assert 'width: 1.2, color: "#f0b90b"' in js
        assert "shadowBlur: 4" not in js, "黄色平滑线不应再有 4px 外发光"
