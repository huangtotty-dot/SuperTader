# -*- coding: utf-8 -*-
"""资金面 tab（ETF 资金流向，2026-12-17，参考 lishenqi.vip/#/fund）。

守：
  · 后端 `load_etf_fund_panel` SWR：TTL 180s，js_api 只读内存/磁盘，网络在 core.etf_flow 后台单飞；
  · core.etf_flow.build_payload 纯函数聚合（股票型/全部 ETF、分类、历史归档、排行头部并集）；
  · 前端新 tab（侧栏 data-tab=fund + #tab-fund）接线与轮询周期/版本串。

运行：python -m pytest tests/phase3/test_etf_fund_panel.py -q
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import core.etf_flow as ef

_ROOT = Path(__file__).resolve().parents[2]
_GUI = (_ROOT / "gui.py").read_text(encoding="utf-8")
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_HTML = (_ROOT / "web" / "index.html").read_text(encoding="utf-8")


def test_backend_wiring():
    assert "_ETF_FLOW_TTL = 180.0" in _GUI
    assert "def load_etf_fund_panel(self, force=False):" in _GUI
    assert "from core.etf_flow import get_panel" in _GUI
    assert "get_panel(ttl=self._ETF_FLOW_TTL, force=bool(force))" in _GUI
    assert "pooled_get(" in (_ROOT / "core" / "etf_flow.py").read_text(encoding="utf-8")


def test_frontend_wiring():
    assert 'data-tab="fund"' in _HTML and 'id="tab-fund"' in _HTML
    assert 'apiCall("load_etf_fund_panel", !!force)' in _JS
    assert "const ETFFLOW_POLL_MS = 60000;" in _JS
    assert "setInterval(etfFundTick, ETFFLOW_POLL_MS)" in _JS
    assert 'if (tab === "fund") { _efEnsureTimer(); loadEtfFund(false); }' in _JS
    m = re.search(r"app\.js\?v=([0-9a-z]+)", _HTML)
    assert m and f"app_boot_{m.group(1)}" in _JS
    assert "style.css?v=20261217h" in _HTML


def _raw(code, name, *, pct=1.0, amount=5e8, scale=1e10, net=1e8,
         net5=2e8, net10=3e8, d="20261217"):
    return {"f12": code, "f14": name, "f2": 2.5, "f3": pct, "f6": amount, "f20": scale,
            "f38": 4e9, "f62": net, "f184": 12.3, "f164": net5, "f174": net10,
            "f165": 1.1, "f175": 2.2, "f66": net * 0.6, "f72": net * 0.4,
            "f78": -net * 0.2, "f84": -net * 0.8, "f297": d, "f124": 1}


def test_build_payload_aggregates_and_scopes():
    rows = [
        _raw("510300", "沪深300ETF华泰柏瑞", pct=1.2, amount=5e8, scale=1e10, net=1e8, net5=2e8, net10=3e8),
        _raw("512480", "半导体ETF国联安", pct=-0.5, amount=2e8, scale=4e9, net=-0.4e8, net5=-1e8, net10=2e8),
        _raw("511990", "华宝添益ETF", pct=0.0, amount=9e8, scale=5e10, net=0.8e8, net5=0.9e8, net10=1e8),
    ]
    p = ef.build_payload(rows)
    assert p["available"] and p["asof"] == "2026-12-17" and p["n_funds"] == 3
    assert p["n_stock"] == 2                     # 货币基金不计入股票型
    sa, ss = p["summary_all"], p["summary_stock"]
    assert abs(sa["net"] - 1.4) < 1e-6           # (1e8 - 0.4e8 + 0.8e8)/1e8 = 1.4 亿
    assert abs(ss["net"] - 0.6) < 1e-6           # (1e8 - 0.4e8)/1e8 = 0.6 亿
    assert abs(sa["net5"] - 1.9) < 1e-6
    assert abs(sa["net10"] - 6.0) < 1e-6
    assert abs(sa["amount"] - 16.0) < 1e-6
    assert abs(sa["scale"] - 640.0) < 1e-6
    assert sa["pos"] == 2 and sa["neg"] == 1
    assert ss["up"] == 1 and ss["down"] == 1
    names = [c["name"] for c in p["categories_all"]]
    assert "宽基" in names and "行业主题" in names and "货币" in names
    assert "货币" not in [c["name"] for c in p["categories_stock"]]
    # 排行行已换算亿元并带分类
    row = next(r for r in p["rows"] if r["code"] == "510300")
    assert row["cat"] == "宽基" and abs(row["net"] - 1.0) < 1e-6 and abs(row["net10"] - 3.0) < 1e-6


def test_history_appends_and_keeps_old_days():
    rows = [_raw("510300", "沪深300ETF华泰柏瑞", net=1e8, d="20261217")]
    old = {"2026-12-16": {"all": {"net": -5.0, "amount": 10.0}, "stock": {"net": -4.0, "amount": 8.0}}}
    p = ef.build_payload(rows, old)
    hs = {h["date"]: h for h in p["history"]}
    assert "2026-12-16" in hs and "2026-12-17" in hs
    assert abs(hs["2026-12-17"]["all"]["net"] - 1.0) < 1e-6
    assert hs["2026-12-16"]["all"]["net"] == -5.0
    assert p["history_days"] == 2


def test_watch_codes_always_in_ranking_rows():
    # 400 只、持仓码净额居中（不在任何头部/尾部榜单里）：并集截断后仍必须保留
    rows = [_raw(f"51{i:04d}", f"测试ETF{i}", net=(i - 200) * 1e6, net5=(i - 200) * 1e6,
                 net10=(i - 200) * 1e6, amount=(i + 1) * 1e6, scale=(i + 2) * 1e6)
            for i in range(1, 401)]
    p = ef.build_payload(rows, watch_codes=["510200"])
    codes = {r["code"] for r in p["rows"]}
    # 规模/成交/净额头部并集有限；但持仓码必须始终带上
    assert len(p["rows"]) < len(rows)
    assert "510200" in codes


def test_classify_basic():
    assert ef.classify("华宝添益ETF") == "货币"
    assert ef.classify("30年国债ETF") == "债券"
    assert ef.classify("黄金ETF华安") == "商品"
    assert ef.classify("恒生科技ETF") == "跨境"
    assert ef.classify("沪深300ETF") == "宽基"
    assert ef.classify("红利低波ETF") == "策略"
    assert ef.classify("半导体ETF") == "行业主题"


def _extract_js_fn(src, name):
    i = src.index(f"function {name}(")
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i:j + 1]
    raise AssertionError(f"{name} 花括号不配平")


def test_frontend_render_smoke_with_node():
    """node DOM 桩真跑 renderEtfFund/renderEfRank：防 TDZ/运行时错误导致整页空白。"""
    node = shutil.which("node")
    if not node:
        return
    rows = [
        _raw("510300", "沪深300ETF华泰柏瑞", pct=1.2, net=1e8, net5=2e8, net10=3e8),
        _raw("512480", "半导体ETF国联安", pct=-0.5, net=-0.4e8, net5=-1e8, net10=2e8),
        _raw("511990", "华宝添益ETF", pct=0.0, net=0.8e8, net5=0.9e8, net10=1e8),
    ]
    payload = ef.build_payload(rows)
    fns = ["esc", "fmt", "clsOf", "_efScopeKey", "_efSummary", "_efCats",
           "_efSigned", "_efEsc", "renderEtfFundEmpty", "setEfScope", "setEfPeriod", "setEfMetric", "setEfSort",
           "_efSortUI", "renderEtfFund", "drawEfChart", "drawEfCat", "renderEfRank"]
    body = "\n".join(_extract_js_fn(_JS, n) for n in fns)
    js = (
        "const els={}; global.document={visibilityState:'visible',"
        "getElementById:id=>els[id]||(els[id]={id,innerHTML:'',textContent:'',value:'',style:{},"
        "classList:{contains:()=>true,toggle:()=>{}},dataset:{}}),"
        "querySelectorAll:()=>[]};\n"
        "const charts={}; global.echRender=(id,opt)=>{charts[id]=opt;};"
        "global.echClear=id=>{delete charts[id];};\n"
        "const ETFFLOW_POLL_MS=60000; let efData=null, efScope='stock', efPeriod=22,"
        " efMetric='net', efSort='net', efTimer=null, efBusy=false, efRetryTimer=null, efRetryN=0;\n"
        + body + "\n"
        + "efData=" + json.dumps(payload, ensure_ascii=False) + ";\n"
        "renderEtfFund();\n"
        "const res={cards:els.efCards.innerHTML,rank:els.efRankBody.innerHTML,"
        "cat:els.efCatBody.innerHTML,chartTitle:els.efChartTitle.textContent,"
        "hasChart:!!charts.efChart&&charts.efChart.series[0].type==='bar',"
        "hasCatChart:!!charts.efCatChart&&charts.efCatChart.series[0].type==='bar'};\n"
        "els.efSearch.value='510300'; renderEfRank(); res.searchRank=els.efRankBody.innerHTML;\n"
        "els.efSearch.value=''; efScope='all'; renderEtfFund(); res.allRank=els.efRankBody.innerHTML;\n"
        "process.stdout.write(JSON.stringify(res));"
    )
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "ef.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([node, str(fp)], timeout=30)
    r = json.loads(out.decode("utf-8"))
    assert "主力净流入（今日）" in r["cards"] and "+0.6" in r["cards"] and "总规模" in r["cards"]
    assert r["hasChart"] and r["hasCatChart"]
    assert "沪深300ETF华泰柏瑞" in r["rank"]
    assert "半导体ETF国联安" in r["rank"]
    assert "华宝添益ETF" not in r["rank"], "股票型口径下不应出现货币 ETF"
    assert "510300" in r["searchRank"] and "512480" not in r["searchRank"]
    assert "华宝添益ETF" in r["allRank"], "全部ETF口径下包含货币 ETF"
    assert "宽基" in r["cat"] and "货币" not in r["cat"]
