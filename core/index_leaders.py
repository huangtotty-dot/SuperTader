# -*- coding: utf-8 -*-
"""指数「市值前 N」名单（2026-11-24 owner；2026-12-01 扩展 50 只档）。

口径（owner 2026-11-24 拍板「每个指数选取市值最大的股票」；2026-12-01 owner：
科创50 扩到 50 只、新增上证50 50 只、新增创业板50 50 只）：

  · 上证指数  = 沪市 A 股（**含科创板**）总市值前 10
  · 上证50    = 沪市 A 股总市值前 50（成分近似：上证50 本来就是沪市最大的 50 只）
  · 深证成指  = 深市 A 股（**含创业板**）总市值前 10
  · 创业板指  = 创业板前 10
  · 创业板50  = 创业板前 50（成分近似，同上）
  · 科创50    = 科创板前 50（= 科创板本身最大的 50 只）
  · 中证500 / 中证1000 = **先取成分表**（新浪"最新成分"分页）再按总市值取前 10
    （2026-12-05 owner：中证1000 改为 **市值前20 / 中段20 / 末端20** 三段展示，
     行带 `seg` 字段；中段 = 排名居中的 20 只）
    ——这两个指数横跨全市场，没法用某一个板块近似。

为什么宽基用"板块前 N"而不是逐只成分：上证综指 = 全部沪市股票，深证成指 = 深市
最大的 500 只，创业板指 = 创业板最大的 100 只，科创 50 = 科创板最大的 50 只
⇒ 这些指数的前 N 大权重与对应板块的总市值前 N 一致，一次 clist 请求即可；
中证 500 / 1000 是中盘/小盘切片，只有成分表能确定。

数据源（2026-11-24 owner：「使用 gm 的数据」）：
  · **主源 = GM `stk_get_index_constituents`**：一次调用拿到**全部成分 + 总市值**
    （`market_value_total`，亿元）与权重 ⇒ 每个指数 1 个请求，排序后取前 N
    （N 见 `_IDX_COUNTS`，默认 10；上证50/创业板50/科创50 = 50）；
    再 `get_instruments` 批量取名字。GM 对指数成分是**官方口径**（例如科创50
    以 GM 成分表为准，新上市未纳入的票不会混进来）。
  · **兜底**（GM 不可用/未授权）：宽基走东财 clist 按 f20 降序；中证系走新浪成分分页
    + 东财批量市值。仅首次/跨日时后台跑一次。

每行另带 `c0` / `c5` 两个**基准收盘**（本地日线缓存，零网络、只读）：
  前端用实时价算 5 日涨幅 = 最新价 / c5 − 1（2026-12-01 owner：「再加上5日涨幅」），
  c0 只给实时行情未到的首帧兜底。

缓存与 SWR：结果落 `t_io/cache/index_leaders.json`（按自然日）。
  · 有缓存（哪怕昨天的）⇒ 立即返回旧档；跨日则后台单飞重建；
  · 从未成功过 ⇒ `pending=True`，前端显示"名单准备中"；
  · 任何异常都保留旧档，绝不抛到 js_api 线程。
"""
from __future__ import annotations

import json
import os
import threading as _threading
import time as _time
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CACHE_FP = os.path.join(_ROOT, "t_io", "cache", "index_leaders.json")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
_N = 10                       # 每个指数默认取市值最大的 N 只
# 2026-12-01 owner：「科创50 拓展到 50 支股票」「增加上证50/创业板50 的 50 支」
# —— 这三个指数本身就是 50 只成分，直接按市值排前 50（GM 成分表下即全部成分）。
_IDX_COUNTS = {"上证50": 50, "创业板50": 50, "科创50": 50, "沪深300": 300}
_POLITE_SEC = 0.25            # 请求间隔（新浪分页多，别把对方打急）


def _n_for(name: str) -> int:
    return _IDX_COUNTS.get(name, _N)


# 指数 → GM 符号（主源）。顺序 = 前端方格顺序。
_GM_INDICES = (
    ("上证指数", "SHSE.000001"),
    ("上证50", "SHSE.000016"),
    ("沪深300", "SHSE.000300"),
    ("深证成指", "SZSE.399001"),
    ("创业板指", "SZSE.399006"),
    ("创业板50", "SZSE.399673"),
    ("科创50", "SHSE.000688"),
    ("中证500", "SHSE.000905"),
    ("中证1000", "SHSE.000852"),
)
# 兜底①：宽基 → 东财 clist 的 fs 过滤串（拆成单串分别请求再合并，见 _em_top_multi）
_SEGMENTS = (
    ("上证指数", ("m:1+t:2", "m:1+t:23")),   # 沪A + 科创板
    ("上证50", ("m:1+t:2",)),                # 沪A（上证50 不含科创板）
    ("深证成指", ("m:0+t:6", "m:0+t:80")),   # 深A + 创业板
    ("创业板指", ("m:0+t:80",)),
    ("创业板50", ("m:0+t:80",)),
    ("科创50", ("m:1+t:23",)),
)
# 兜底②：中证系走新浪成分表（indexid）
_CSI = (
    ("中证500", "000905"),
    ("中证1000", "000852"),
)
_ORDER = tuple(name for name, _ in _GM_INDICES)

_state = {"data": None, "ts": 0.0, "running": False}
_lock = _threading.Lock()


# ---------------- 数据源（可被测试替换） ----------------
def _get(host: str, path: str, timeout: float = 8.0, encoding: str = "utf-8") -> str:
    """⚠️ `encoding` **必须显式**：`pooled_get` 默认按 gbk 解码（腾讯口径），
    东财 JSON 是 UTF-8 ⇒ 用默认会把股票名解成乱码（2026-11-24 真机：方格全是"浠ｇ悊…"）。
    新浪成分页是 GBK，调用处显式传 encoding="gbk"。"""
    from core.market_data.http_pool import pooled_get
    return pooled_get(host, path, timeout,
                      {"User-Agent": _UA, "Referer": "https://quote.eastmoney.com/"},
                      encoding=encoding)


def _em_top(fs: str, n: int = _N):
    """东财 clist 按总市值降序取前 n → [{code,name,mktcap}]；失败/空 → []。"""
    path = (f"/api/qt/clist/get?pn=1&pz={max(n, 20)}&po=1&np=1&fltt=2&invt=2"
            f"&fid=f20&fs={fs}&fields=f12,f14,f20")
    for attempt in range(4):
        try:
            d = json.loads(_get("push2.eastmoney.com", path))
            rows = ((d.get("data") or {}).get("diff") or [])
            out = []
            for x in rows:
                code = str(x.get("f12") or "")
                name = str(x.get("f14") or "").strip()
                try:
                    cap = float(x.get("f20") or 0.0)
                except Exception:
                    cap = 0.0
                if len(code) == 6 and code.isdigit() and name and cap > 0:
                    out.append({"code": code, "name": name, "mktcap": cap})
            out.sort(key=lambda r: -r["mktcap"])
            return out[:n]
        except Exception:
            _time.sleep(0.8 + attempt * 1.2)     # 1.2s / 2s / 3.2s：东财限流是常态
    return []


def parse_sina_components(html: str):
    """新浪「最新成分」页 → [(mkt, code, name)]（去重、剔除指数自身链接）。

    页面是 GBK 编码的表格，成分逐行形如 `<a href=".../sh688981/">中芯国际</a>`；
    表头/导航还会链到指数本身（上证指数/深证成指/沪深300…）⇒ 按 6 位代码 + 名称过滤。
    """
    import re
    pairs = re.findall(r'href="[^"]*?/(s[hz]\d{6})/?[^"]*"[^>]*>([^<]{1,14})</a>', html or "")
    _IDX_CODES = {"000001", "399001", "000300", "000905", "000852", "000688",
                  "399006", "899050", "000016", "000010", "399005"}
    out, seen = [], set()
    for mkt, nm in pairs:
        code = mkt[2:]
        nm = (nm or "").strip()
        if code in _IDX_CODES or not nm:
            continue
        if nm.endswith(("指数", "成指", "成份")):
            continue
        if code in seen:
            continue
        seen.add(code)
        out.append((mkt, code, nm))
    return out


def _sina_members(idx_code: str, max_pages: int = 40):
    """新浪最新成分（分页）→ {code: name}；任一页失败就返回已取到的部分。"""
    got: dict = {}
    for page in range(1, max_pages + 1):
        if page == 1:
            path = f"/corp/go.php/vII_NewestComponent/indexid/{idx_code}.phtml"
        else:
            path = f"/corp/go.php/vII_NewestComponent/indexid/{idx_code}/page/{page}.phtml"
        try:
            raw = _get("vip.stock.finance.sina.com.cn", path, 10.0, encoding="gbk")
        except Exception:
            break
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("gbk", "replace")
        rows = parse_sina_components(raw)
        if not rows:
            break
        before = len(got)
        for _mkt, code, nm in rows:
            got.setdefault(code, nm)
        if len(got) == before:      # 该页没有新码 ⇒ 到头了
            break
        _time.sleep(_POLITE_SEC)
    return got


def _em_caps(codes, chunk: int = 60):
    """东财 ulist 批量取总市值 → {code: (name, cap)}；失败块跳过。"""
    out: dict = {}
    codes = list(codes)
    for i in range(0, len(codes), chunk):
        part = codes[i:i + chunk]
        secids = ",".join(("1." if c[:1] in ("5", "6") else "0.") + c for c in part)
        path = ("/api/qt/ulist.np/get?fltt=2&invt=2&fields=f12,f14,f20&secids=" + secids)
        for attempt in range(2):
            try:
                d = json.loads(_get("push2.eastmoney.com", path))
                for x in ((d.get("data") or {}).get("diff") or []):
                    code = str(x.get("f12") or "")
                    cap = 0.0
                    try:
                        cap = float(x.get("f20") or 0.0)
                    except Exception:
                        cap = 0.0
                    if code and cap > 0:
                        out[code] = (str(x.get("f14") or code), cap)
                break
            except Exception:
                _time.sleep(0.8 + attempt * 1.2)
        _time.sleep(_POLITE_SEC * 0.6)
    return out


def _csi_top(idx_code: str, n: int = _N):
    """中证系：成分表 → 总市值 → 前 n。"""
    members = _sina_members(idx_code)
    if not members:
        return []
    caps = _quotes_caps(members.keys()) or {}
    if not caps:                        # 腾讯也挂了再试东财 ulist（历史上可用）
        caps = _em_caps(members.keys())
    rows = []
    for code, (nm, cap) in caps.items():
        nm = nm or members.get(code) or code
        rows.append({"code": code, "name": nm, "mktcap": cap})
    rows.sort(key=lambda r: -r["mktcap"])
    return rows[:n]


def _norm(rows, n: int = _N):
    """兜底归一：去坏行 + 按市值降序 + 截前 n（数据源偶发乱序/多给，别把脏样子传下去）。"""
    rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("code")]
    rows.sort(key=lambda r: -(r.get("mktcap") or 0.0))
    return rows[:n]


_gma_cache = {"gma": None}


def _gma():
    """GM SDK 句柄（懒加载 + 进程内缓存）。"""
    if _gma_cache["gma"] is None:
        from core.market_data.gm_provider import GmProvider
        _gma_cache["gma"] = GmProvider()._gma
    return _gma_cache["gma"]


def _gm_names(gma, gm_symbols):
    """GM 批量取名字 → {6位码: 名称}（取不到就回落代码）。"""
    out = {}
    try:
        rows = gma.get_instruments(list(gm_symbols), fields="symbol,sec_name") or []
        for r in rows:
            sym = str(r.get("symbol") or "")
            nm = str(r.get("sec_name") or "").strip()
            if sym and nm:
                out[sym.split(".")[-1]] = nm
    except Exception:
        pass
    return out


def _gm_top(index_symbol: str, n: int = _N):
    """GM 官方指数成分 → 按总市值降序取前 n。

    `stk_get_index_constituents` 一次调用就带 `market_value_total`（亿元）与权重
    ⇒ 不再逐只查市值（原东财 ulist 要按 50 只/请求切块，中证1000 就是 20 个请求）。
    """
    gma = _gma()
    df = gma.stk_get_index_constituents(index_symbol)
    if df is None or not hasattr(df, "sort_values") or len(df) == 0:
        return []
    df = df.sort_values("market_value_total", ascending=False).head(n)
    gsyms, rows = [], []
    for r in df.itertuples():
        sym = str(getattr(r, "symbol", "") or "")
        code = sym.split(".")[-1]
        if len(code) != 6 or not code.isdigit():
            continue
        try:
            cap_yi = float(getattr(r, "market_value_total", 0) or 0.0)
        except Exception:
            cap_yi = 0.0
        gsyms.append(sym)
        rows.append({"code": code, "name": code, "mktcap": cap_yi * 1e8})
    names = _gm_names(gma, gsyms) if gsyms else {}
    for r in rows:
        r["name"] = names.get(r["code"]) or r["name"]
    return _norm(rows, n)


# 2026-12-05 owner：「中证1000 选择市值前20 中段20 末端20 进行显示」。
# 中证1000 有 1000 只成分，单看头部看不出中段/尾部的市值分布；三段各 20 只：
#   前20 = 市值第 1~20；中段20 = 第 (L/2−10+1)~第 (L/2+10)（L=1000 ⇒ 491~510）；
#   末端20 = 市值最小 20 只。`seg` 字段随行下发，前端按组展示。
_CSI1000_SEG = 20


def _seg_slices(rows, k: int = _CSI1000_SEG):
    """按市值降序的全量成分 → 前 k / 中段 k / 末端 k（带 `seg` 标签）。"""
    rows = [r for r in (rows or []) if isinstance(r, dict) and r.get("code")]
    rows.sort(key=lambda r: -(r.get("mktcap") or 0.0))
    L = len(rows)
    picks = [("前20", rows[:k])]
    if L >= 3 * k:                                  # 中段 = 排名居中的那 k 只
        mid0 = L // 2 - k // 2
        picks.append(("中段20", rows[mid0:mid0 + k]))
    picks.append(("末端20", rows[-k:]))
    out, seen = [], set()
    for seg, part in picks:
        for r in part:
            key = (r.get("code"), seg)
            if key in seen:
                continue
            seen.add(key)
            rr = dict(r)
            rr["seg"] = seg
            out.append(rr)
    return out


def _build_csi1000():
    """中证1000 全量成分 → 三段各 20 只。

    复用既有两源（测试可 monkeypatch 同一入口）：
      · 主源 `_gm_top("SHSE.000852", 1000)`：GM 官方成分 + 总市值；
      · 兜底 `_csi_top("000852", 1000)`：新浪成分表 + 东财批量市值。
    """
    rows = []
    try:
        rows = _gm_top("SHSE.000852", 1000)
    except Exception:
        rows = []
    if not rows:
        try:
            rows = _csi_top("000852", 1000)
        except Exception:
            rows = []
    return _seg_slices(rows)


def _quotes_caps(codes):
    """QuoteBus 批量快照 → {code: (name, 总市值元)}（腾讯口径，永不抛）。

    2026-12-06：东财 `push2` ulist 在本机被风控（RemoteDisconnected）、GM 终端不可用 ⇒
    `_em_caps` 拿不到市值。腾讯快照一直可用（f45=总市值，亿元），作为主兜底源。
    """
    out = {}
    codes = [str(c) for c in (codes or []) if c]
    if not codes:
        return out
    try:
        from core.market_data import quote_bus as _qb
        qs = _qb.get_quotes(codes, 3600.0) or {}
    except Exception:
        qs = {}
    for c in codes:
        q = qs.get(c) or {}
        try:
            cap_yi = float(q.get("mktcap") or 0.0)
        except Exception:
            cap_yi = 0.0
        out[c] = (str(q.get("name") or c), cap_yi * 1e8)
    return out


def _membership_rows(index_name, n):
    """指数名 → 成分 + 市值（`core.index_membership` 完整档 + QuoteBus 市值），按市值降序取前 n。

    GM/东财 clist 都不可用时的主兜底（2026-12-06）；n=None ⇒ 全部。
    """
    try:
        from core.index_membership import members_of
        codes = members_of(index_name)
    except Exception:
        return []
    if not codes:
        return []
    caps = _quotes_caps(codes)
    rows = []
    for c in codes:
        nm, cap = caps.get(c) or (c, 0.0)
        rows.append({"code": c, "name": nm, "mktcap": cap})
    rows.sort(key=lambda r: -(r.get("mktcap") or 0.0))
    return rows if n is None else rows[:int(n)]


def _build_hs300():
    """沪深300 **全部成分**（2026-12-06 owner：「市场风向标中补充沪深300全部成分股」）。

    成员 = `core.index_membership`（东财数据中心完整档，正好 300 只、随调样更新）；
    名称/总市值 = QuoteBus 共享快照（东财 push2/GM 在本机都不可用）。
    快照取不到的票**仍列出**（市值列前端显示 ⏳/—），至少名单是完整的。
    """
    try:
        from core.index_membership import members_of
        codes = members_of("沪深300")
    except Exception:
        codes = []
    if not codes:                       # 兜底：老路径（GM 成分 / 东财 clist）
        try:
            return _gm_top("SHSE.000300", 300)
        except Exception:
            return []
    caps = _quotes_caps(codes)
    rows = []
    for c in codes:
        nm, cap = caps.get(c) or (c, 0.0)
        rows.append({"code": c, "name": nm, "mktcap": cap})
    rows.sort(key=lambda r: -(r.get("mktcap") or 0.0))
    return rows


def _em_top_multi(fss, n: int = _N):
    """多个 fs 分片分别取 top，合并后按市值取前 n（某一片失败不影响其它片）。"""
    rows = []
    for fs in fss:
        rows.extend(_em_top(fs, n))
        _time.sleep(_POLITE_SEC)
    return _norm(rows, n)


_EM_FS = dict(_SEGMENTS)
_CSI_IDX = dict(_CSI)


def _base_closes(dates, closes, today, spans=(0, 5)):
    """收盘序列 → {c0: 最近已完成日收盘, c5: 5 个交易日前的收盘}（都**不含今天**）。

    2026-12-01 owner：「再加上5日涨幅」——前端拿实时价算 `最新价 / c5 − 1`，
    所以这里只把**基准收盘**写进名单（名单日频，盘中不变）；
    `c0` 只给"实时行情还没到的首帧"兜底（静态 5 日涨幅）。
    今天那根（盘中半成品/收盘后确认）一律剔除：今天由实时价代表。
    停牌/缓存太旧（>12 自然日）⇒ 判无，别拿几个月前的价冒充。
    """
    try:
        idx = len(dates) - 1
        while idx >= 0 and str(dates[idx])[:10] >= str(today)[:10]:
            idx -= 1
        if idx < 0:
            return {}
        from core.chart_cache import natural_gap_days
        if natural_gap_days(dates[idx]) > 12:
            return {}
        out = {}
        for n in spans:
            j = idx - n
            if j < 0:
                continue
            try:
                v = float(closes[j])
            except Exception:
                continue
            if v > 0:
                out[f"c{n}"] = round(v, 3)
        return out
    except Exception:
        return {}


def _last_closes(code, spans=(0, 5)):
    """读本地日线缓存（**只读**，后台构建线程里跑）→ `_base_closes`。永不抛。"""
    try:
        from core import chart_cache as _cc
        dates, closes = _cc.daily_close_series(_cc.daily_fp(code))
        if not dates:
            return {}
        return _base_closes(dates, closes, datetime.now().strftime("%Y-%m-%d"), spans)
    except Exception:
        return {}


def _build() -> dict:
    items = {}
    for name, gsym in _GM_INDICES:
        n = _n_for(name)
        rows = []
        if name == "中证1000":              # 2026-12-05：前20 / 中段20 / 末端20 三段
            rows = _build_csi1000()
        elif name == "沪深300":             # 2026-12-06 owner：全部成分（300 只）
            rows = _build_hs300()
        else:
            try:
                rows = _gm_top(gsym, n)
            except Exception:
                rows = []
            if not rows:                   # GM 不可用 ⇒ 成分档 + QuoteBus 市值（2026-12-06）
                try:
                    rows = _membership_rows(name, n)
                except Exception:
                    rows = []
            if not rows:                   # 再兜底（宽基东财 clist / 中证新浪）
                try:
                    if name in _EM_FS:
                        rows = _em_top_multi(_EM_FS[name], n)
                    elif name in _CSI_IDX:
                        rows = _norm(_csi_top(_CSI_IDX[name], n), n)
                except Exception:
                    rows = []
        if rows:
            # 5 日涨幅的基准收盘（c0/c5）：本地日线缓存，只读、带进程内记忆化；
            # 全部指数合计 ~200 只，首次冷解析 ~1 秒，之后跨指数重复的票直接命中缓存。
            for r in rows:
                try:
                    r.update(_last_closes(r.get("code")))
                except Exception:
                    pass
            items[name] = rows
    return items


# ---------------- 缓存 / SWR ----------------
def _read_disk() -> dict:
    try:
        with open(_CACHE_FP, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), dict):
            return d
    except Exception:
        pass
    return {}


def _write_disk(d: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_CACHE_FP), exist_ok=True)
        tmp = _CACHE_FP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, _CACHE_FP)
    except Exception:
        pass


# 4=2026-12-01 加 5 日涨幅基准（c0/c5）+ 新增上证50/创业板50 且科创50 扩到 50 只
#   （旧档没有 c5 / 只有 10 行 ⇒ 判废重建）
_SCHEMA = 6          # 5=2026-12-05 中证1000 三段；6=2026-12-06 新增沪深300 全成分（旧档判废）


def _today() -> str:
    return datetime.now().strftime("%Y%m%d")


def _kick_build() -> None:
    def _bg():
        try:
            items = _build()
            if items:
                d = {"date": _today(), "schema": _SCHEMA,
                     "built_at": datetime.now().strftime("%H:%M:%S"),
                     "items": items}
                _write_disk(d)
                with _lock:
                    _state.update({"data": d, "ts": _time.time()})
        except Exception:
            pass
        finally:
            with _lock:
                _state["running"] = False
    _threading.Thread(target=_bg, daemon=True, name="index-leaders").start()


def get_cached(ttl_sec: float = 86400.0) -> dict:
    """给 js_api 用：**只读缓存 + 后台单飞重建**，绝不在这里打网络。

    返回 {date, built_at, items: {指数名: [{code,name,mktcap}]}, pending}。
    缓存过期（跨自然日）仍有旧档 ⇒ 先回旧档 + 后台重建（pending=False）；
    完全无档 ⇒ pending=True（前端显示"名单准备中"）。
    """
    now = _time.time()
    with _lock:
        d = _state.get("data")
        fresh = d is not None and (now - float(_state.get("ts") or 0.0)) < ttl_sec
    if not fresh:
        disk = _read_disk()
        if disk:
            with _lock:
                if not _state.get("data"):
                    _state.update({"data": disk, "ts": now})
            d = disk
    if d is None:
        disk = _read_disk()
        if disk:
            d = disk
    if d is not None and int(d.get("schema") or 0) != _SCHEMA:
        d = None            # 旧 schema（乱码名字）不可信：当无缓存，等后台重建
    # 不完整（缺任一指数）也判过期：旧版本/兜底失败时可能只落了一部分名单，
    # 若只按日期判，缺的那格会**整天不出现**（2026-11-24 真机踩到：上证指数缺失）。
    _missing = bool(d) and any(k not in (d.get("items") or {}) for k, _ in _GM_INDICES)
    stale = (not d) or str(d.get("date") or "") != _today() or _missing
    if stale:
        with _lock:
            if not _state.get("running"):
                _state["running"] = True
                _kick_build()
    if not d:
        return {"date": None, "items": {}, "pending": True}
    # 按固定顺序整理（前端按这个顺序铺格子；缺的指数不补）
    items = {k: d["items"][k] for k in _ORDER if d["items"].get(k)}
    return {"date": d.get("date"), "built_at": d.get("built_at") or "",
            "items": items, "pending": False}
