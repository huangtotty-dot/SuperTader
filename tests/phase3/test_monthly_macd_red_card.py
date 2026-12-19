# -*- coding: utf-8 -*-
"""选股猎手「箱体震荡个股」→「月线MACD翻红」（2026-12-17 owner）。

守：
  · 后端 load_monthly_macd_red(date)：全池本地日线 → 自然月收盘 → 月线 MACD(12,26,9)；
    月柱 DIF−DEA > 0 即命中；按日缓存、后台单飞；js_api 只读缓存。
  · 前端卡片 hunterMonthlyMacdCard / renderMonthlyMacdRedStocks 替换原箱体震荡个股；
    支持日期选择、只看本月刚翻红、🌙 翻红月数色标、双击 K 线、+股池。
  · 架构守卫：新端点登记 TTL 表（244 行附近）。

运行：python -m pytest -q tests/phase3/test_monthly_macd_red_card.py
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_JS = (_ROOT / "web" / "app.js").read_text(encoding="utf-8")
_GUI = (_ROOT / "gui.py").read_text(encoding="utf-8")


def _extract_fn(name: str) -> str:
    i = _JS.index(f"function {name}(")
    depth = 0
    for j in range(i, len(_JS)):
        if _JS[j] == "{":
            depth += 1
        elif _JS[j] == "}":
            depth -= 1
            if depth == 0:
                return _JS[i:j + 1]
    raise AssertionError(f"{name} 括号不配平")


def test_backend_wiring():
    assert "def load_monthly_macd_red(self, date=None):" in _GUI
    assert "_MONTHLY_MACD_RED_TTL = 86400.0" in _GUI
    assert "def _compute_monthly_macd_red(self, day):" in _GUI
    assert 'apiCall("load_monthly_macd_red", day)' in _JS
    assert "const MONTHLY_MACD_RED_TTL_MS = 300000;" in _JS


def test_frontend_replaced_box_osc_card():
    assert "function hunterMonthlyMacdCard(" in _JS
    assert "function renderMonthlyMacdRedStocks(" in _JS
    assert "function loadMonthlyMacdRedStocks(" in _JS
    assert "hunterMonthlyMacdCard(h.date || todayStr())" in _JS
    assert "loadMonthlyMacdRedStocks(false, h.date || todayStr())" in _JS
    assert "箱体震荡个股扫描中" not in _JS, "选股猎手卡片已换成月线MACD翻红"
    assert "hunterBoxOscCard" not in _JS
    assert "load_box_osc_hist" not in _JS
    assert "只看本月刚翻红" in _JS
    assert "月线MACD翻红" in _JS
    assert "let _mmrOnlyFlip = true;" in _JS, "默认只看本月刚翻红（扫描结果太多）"


def test_monthly_snapshot_has_dif_dea_hist():
    import gui
    # 36+ 个月缓慢上涨 → 月柱红
    closes = [5.0 + 0.08 * i for i in range(48)]
    snap = gui.monthly_macd_snapshot(closes)
    assert snap and snap["red"] is True
    assert snap["hist"] > 0 and snap["dif"] > snap["dea"]
    assert "flip_bars_ago" in snap
    assert gui.monthly_macd_snapshot([1, 2, 3]) is None


def _fake_daily_rows(n=760):
    # 每天一根，跨约 38 个月；价格缓涨 ⇒ 月线多头顶部红柱
    import datetime
    d0 = datetime.date(2023, 9, 1)
    out = []
    i = 0
    d = d0
    while len(out) < n:
        if d.weekday() < 5:
            i += 1
            out.append({"date": d.strftime("%Y-%m-%d"), "close": round(5.0 + 0.02 * i, 3)})
        d += datetime.timedelta(days=1)
    return out


def test_compute_monthly_macd_red_synthetic(monkeypatch, tmp_path):
    import gui
    root = tmp_path
    (root / "t_io" / "cache" / "daily_kline").mkdir(parents=True)
    rows = _fake_daily_rows()
    (root / "t_io" / "cache" / "daily_kline" / "601398.json").write_text(
        json.dumps({"rows": rows}), encoding="utf-8")
    hunter = root / "stock_hunter"
    hunter.mkdir()
    (hunter / "watchlist_concept.json").write_text(
        json.dumps({"601398": {"name": "测试银行", "category": "金融"}}), encoding="utf-8")
    monkeypatch.setattr(gui, "BASE", root)
    monkeypatch.setattr(gui, "HUNTER_DIR", hunter)
    monkeypatch.setattr(gui, "_concept_board", lambda: {})
    api = object.__new__(gui.Api)
    monkeypatch.setattr(api, "_instrument_names", lambda: {})
    day = rows[-1]["date"]
    out = api._compute_monthly_macd_red(day)
    assert out["available"] is True and out["schema"] == 2
    assert out["scanned"] == 1
    # 缓涨月线收盘：月柱应为红（若最后几个月刚好转红也满足 red）
    assert out["count"] >= 1
    s = out["stocks"][0]
    assert s["code"] == "601398" and s["name"] == "测试银行"
    assert s["hist"] > 0 and "flip_bars_ago" in s and s["month"]


def test_frontend_render_smoke_node():
    node = shutil.which("node")
    if not node:
        return
    fns = ["esc", "fmt", "focusMonthlyBand", "_mmrMoonHtml",
           "toggleMonthlyMmOnlyFlip", "renderMonthlyMacdRedStocks"]
    body = "\n".join(_extract_fn(n) for n in fns)
    payload = {
        "available": True, "date": "2026-12-17", "scanned": 1804, "computed_at": "12:00:00",
        "stocks": [
            {"code": "601398", "name": "工商银行", "board": "金融", "price": 8.77, "chg": 1.23,
             "month": "2026-12", "dif": 0.75, "dea": 0.66, "hist": 0.09,
             "flip_bars_ago": 0, "flip": True},
            {"code": "601857", "name": "中国石油", "board": "石油", "price": 9.1, "chg": -0.4,
             "month": "2026-12", "dif": 1.18, "dea": 0.97, "hist": 0.21,
             "flip_bars_ago": 14, "flip": False},
        ],
    }
    js = (
        "const els={}; global.document={getElementById:id=>els[id]||(els[id]={id,innerHTML:'',"
        "textContent:'',value:'',style:{},classList:{toggle:()=>{}}}),"
        "querySelectorAll:()=>[]};\n"
        "const PAYLOAD=" + json.dumps(payload, ensure_ascii=False) + ";\n"
        "let _mmrCache={data:PAYLOAD}, _mmrOnlyFlip=true;\n"
        + body + "\n"
        "renderMonthlyMacdRedStocks(PAYLOAD);\n"
        "const flipHtml=els.hunterMmRedBody.innerHTML, meta=els.hunterMmRedMeta.textContent;\n"
        "toggleMonthlyMmOnlyFlip();\n"
        "const allHtml=els.hunterMmRedBody.innerHTML;\n"
        "process.stdout.write(JSON.stringify({allHtml,meta,flipHtml}));\n"
    )
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "t.js"
        fp.write_text(js, encoding="utf-8")
        out = subprocess.check_output([node, str(fp)], timeout=30)
    r = json.loads(out.decode("utf-8"))
    assert "工商银行" in r["allHtml"] and "中国石油" in r["allHtml"]
    assert "🌙" in r["allHtml"] and "月柱" in r["allHtml"]
    assert "命中 2 只（本月刚翻红 1）" in r["meta"]
    assert "工商银行" in r["flipHtml"] and "中国石油" not in r["flipHtml"]
    assert "当前只看本月翻红 1 只" in r["meta"]
