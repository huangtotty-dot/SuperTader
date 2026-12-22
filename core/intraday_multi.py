# -*- coding: utf-8 -*-
"""多日分时（上证/科创50/创业板指）+ 量能「和前一天同一分钟」对比（2026-11-25 owner）。

需求（owner）：
  · 独立窗口显示 上证指数 / 科创50 / 创业板指 分时；若干天连排，**最多 100 天**；
  · 量能对比前一天：增量红、缩量绿；天与天用竖线分隔；盘中强实时。

数据分层（按 date 合并，后者覆盖前者）
  1) 本地沉淀库 `t_io/cache/index_1min/<code>/<date>.json` —— 每次刷新把今日分时落盘，
     日积月累自然长成 20 天（新浪/腾讯都只给最近 3~5 天，这是"20 天"的唯一长期解）；
  2) GM `index_minute(freq="60s")` —— 可一次取很多天（GM 在线时优先）；
  3) 新浪 `scale=1, datalen=1000` —— 上限 ~5 天（兜底）；
  4) 腾讯 `mkline m1` 640 根 ≈2.6 天，但**没有 amount** ⇒ 不进正式口径（宁缺不混）。
  今日 tail 单独走腾讯分时（累计量差分，3s 缓存）⇒ 盘中强实时。

返回 items[code] = {
  "name", "hist_sig",
  "hist": [{date, pts}], … | None,        # 不含今天；指纹一致 ⇒ None（只发今日 tail）
  "today_date", "prev_date", "today", "as_of",
  "avail_days", "src_days",               # 可用历史天数 / 各来源命中（前端提示用）
}
pts = [hhm, px×1000, amt_万元] 整数（过 pywebview 串行桥）。
"""
from __future__ import annotations

import json
import os
import re
import threading as _threading
import time as _time
from datetime import datetime

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_STORE_DIR = os.path.join(_ROOT, "t_io", "cache", "index_1min")

_INDICES = (
    ("sh000001", "上证指数"),
    ("sh000688", "科创50"),
    ("sz399006", "创业板指"),
    ("sh000852", "中证1000"),      # 2026-11-29 owner：加中证1000（小盘广度更敏感）
    # 2026-12-02 owner：「界面中还是没有发现全A指数和平均股价」⇒ 直接进默认标的表
    ("sh880003", "A股平均股价"),
    ("sh880008", "全A指数"),
)

# 2026-12-02 owner：「多日分时支持显示A股平均股价 以及全A指数」。
#   · sh880003 A股平均股价：东财 secid 47.800005（trends2 近 5 天 1min，含今日实时）；
#     更早历史走通达信本地 vipdoc/sh/minline/sh880003.lc1（客户端下载盘后数据即更新）。
#   · sh880008 全A指数：同花顺「同花顺全A(沪深京)」48_883957（1min ~46 天；线上 502 时
#     退 5min ~200 天）；更早历史走通达信 sh880008.lc1（与等权全A日收益相关 0.999）。
# 两个都是**合成/板块标的**，腾讯/新浪/掘金/tushare 均无对应分钟源。
_SPECIAL = ("sh880003", "sh880008")

_HIST_TTL = 600.0
_TODAY_TTL = 3.0
_MAX_DAYS = 100
_SAVE_MIN_GAP = 30.0          # 今日分时落盘节流（每 code）

_lock = _threading.Lock()
_hist = {}                    # code -> {"ts","days":{date:pts},"sig","src"}
_today = {}                   # code -> {"ts","date","pts"}
_hist_run = set()
_today_run = set()
_save_ts = {}                 # code -> 上次落盘时间


def _norm_pts(rows):
    acc = {}
    for hm, px, amt in rows:
        try:
            hhmm = int(str(hm).replace(":", "")[:4])
            p = float(px or 0)
            a = float(amt or 0)
        except (TypeError, ValueError):
            continue
        if p <= 0:
            continue
        # 只保留连续竞价时段（个股腾讯分时还带 09:15~09:25 竞价与 15:0x 之后的行，
        # 混进来会让"日高/日低"和量能对比失真）
        if not ((930 <= hhmm <= 1130) or (1300 <= hhmm <= 1500)):
            continue
        acc[hhmm] = [hhmm, int(round(p * 1000)), int(round(a / 1e4))]
    return [acc[k] for k in sorted(acc)]


def _parse_hist_df(df):
    out = {}
    try:
        _d = df.copy()
        _t = _d["time"].astype(str)
        _d["_day"] = _t.str[:10]
        _d["_hhm"] = _t.str[11:16].str.replace(":", "", regex=False)
        for day, sub in _d.groupby("_day"):
            pts = _norm_pts(zip(sub["_hhm"].tolist(), sub["close"].tolist(),
                                sub["amount"].tolist()))
            if pts:
                out[str(day)] = pts
    except Exception:
        return {}
    return out


# ---------------- 本地沉淀库 ----------------
def _store_save(code, date, pts, min_pts=30):
    """今日分时落盘（30s 节流；原子替换）。"""
    if not code or not date or not pts or len(pts) < int(min_pts):
        return
    now = _time.time()
    if now - float(_save_ts.get(code) or 0.0) < _SAVE_MIN_GAP:
        return
    _save_ts[code] = now
    try:
        d = os.path.join(_STORE_DIR, code)
        os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, f"{date}.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"date": date, "pts": pts}, f)
        os.replace(tmp, os.path.join(d, f"{date}.json"))
    except Exception:
        pass


def _store_load(code, max_days=_MAX_DAYS + 2):
    out = {}
    d = os.path.join(_STORE_DIR, code)
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json"))[-max_days:]
    except OSError:
        return out
    for n in names:
        try:
            with open(os.path.join(d, n), "r", encoding="utf-8") as f:
                row = json.load(f)
            day = str(row.get("date") or n[:-5])
            pts = row.get("pts") or []
            if day and isinstance(pts, list) and len(pts) >= 30:
                out[day] = pts
        except Exception:
            continue
    return out


# ---------------- 各历史源 ----------------
_IDX_RE = re.compile(r"^(sh000|sh880|sh950|sz399|bj899)\d{3}$", re.I)


def _is_index(code: str) -> bool:
    return bool(_IDX_RE.match(str(code or "").split("_")[0].strip()))


_TDX_ROOTS = [os.environ.get("TDX_HOME") or "", "C:/new_tdx", "D:/new_tdx",
              "C:/zd_zsone", "D:/zd_zsone"]


def _tdx_path(code):
    """通达信 vipdoc/{sh,sz,bj}/minline/{code}.lc1 路径（找不到 → None）。"""
    c = str(code).split("_")[0]
    for root in _TDX_ROOTS:
        if not root:
            continue
        fp = os.path.join(root, "vipdoc", c[:2].lower(), "minline", f"{c}.lc1")
        if os.path.exists(fp):
            return fp
    return None


def _from_tdx(code, days):
    """通达信本地 1 分钟数据（.lc1，32 字节/条）→ {date: pts}。

    记录格式：uint16 date=(year-2004)*2048+month*100+day · uint16 time=分钟数 ·
    float32 开/高/低/收/成交额(元) · int32 量 · int32 保留。
    本地数据是否最新取决于用户是否每天下载盘后数据；合并时 GM/tushare 会覆盖同日数据。
    """
    fp = _tdx_path(code)
    if not fp:
        return {}
    try:
        import struct
        raw = open(fp, "rb").read()
        n = len(raw) // 32
        tail = min(n, max(600, int(days) * 242 * 2))
        out = {}
        for off in range((n - tail) * 32, n * 32, 32):
            d, t, o, h, l, c, amt, vol, _rsv = struct.unpack('<HHfffffii', raw[off:off + 32])
            if d <= 0 or t <= 0 or c <= 0:
                continue
            y = d // 2048 + 2004
            rem = d - (d // 2048) * 2048
            mo, dd = rem // 100, rem % 100
            if not (1 <= mo <= 12 and 1 <= dd <= 31):
                continue
            day = f"{y:04d}-{mo:02d}-{dd:02d}"
            hh, mm = t // 60, t % 60
            hhmm = hh * 100 + mm
            if not ((930 <= hhmm <= 1130) or (1300 <= hhmm <= 1500)):
                continue
            bucket = out.setdefault(day, {})
            bucket[hhmm] = [hhmm, int(round(float(c) * 1000)), int(round(float(amt) / 1e4))]
        return {d: [v[k] for k in sorted(v)] for d, v in out.items() if len(v) >= 100}
    except Exception:
        return {}


def _from_gm(code, days):
    try:
        from core.market_data.facade import get_provider
        prov = get_provider()
        _down = getattr(prov, "_gm_down_until", None)
        if _down is not None and datetime.now() < _down:
            return {}
        df = prov.index_minute(code, count_bars=min((days + 2) * 240 + 60, 20000), freq="60s")
        return _parse_hist_df(df) if df is not None and len(df) else {}
    except Exception:
        return {}


def _from_sina(code):
    try:
        from core.market_data import sina_index
        df = sina_index.fetch_index_minutes(code, scale=1, datalen=1000)
        return _parse_hist_df(df) if df is not None and len(df) else {}
    except Exception:
        return {}


# ---------------- A股平均股价（东财 trends2；含今日实时） ----------------
_EM_AVG_HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"}
_EM_AVG_URL = ("/api/qt/stock/trends2/get?secid=47.800005"
               "&fields1=f1,f2,f3,f4,f5,f6,f7,f8"
               "&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays={n}&iscr=0")
_em_avg_cache = {"ts": 0.0, "data": {}}
_EM_AVG_TTL = 10.0          # 今日 tail 依赖它：10s 级已足够“实时”，再短会反复拉 86KB


def _from_em_avg(ndays: int = 5) -> dict:
    """东财 trends2 → {date: pts}（近 ndays 天 1 分钟，含今日盘中）。失败回旧缓存。"""
    now = _time.time()
    if _em_avg_cache["data"] and (now - float(_em_avg_cache["ts"] or 0.0)) < _EM_AVG_TTL:
        return _em_avg_cache["data"]
    try:
        from core.market_data.http_pool import pooled_get
        raw = pooled_get("push2his.eastmoney.com", _EM_AVG_URL.format(n=int(ndays)),
                         8.0, _EM_AVG_HEADERS, encoding="utf-8")
        rows = ((json.loads(raw) or {}).get("data") or {}).get("trends") or []
        per_day = {}
        for row in rows:
            try:
                parts = str(row).split(",")
                ts = parts[0]
                day, hhmm = ts[:10], ts[11:16]
                price = float(parts[2])
                amt = float(parts[6] or 0)
            except (IndexError, ValueError):
                continue
            per_day.setdefault(day, []).append((hhmm, price, amt))
        out = {d: _norm_pts(v) for d, v in per_day.items()}
        out = {d: p for d, p in out.items() if p}
        if out:
            _em_avg_cache.update({"ts": now, "data": out})
        return out or _em_avg_cache["data"]
    except Exception:
        return _em_avg_cache["data"]


# ---------------- 全A指数（同花顺 48_883957） ----------------
_THS_HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://q.10jqka.com.cn/"}
_THS_ALL_TIME = "/v6/time/48_883957/last.js"
_ths_all_cache = {"ts": 0.0, "data": {}}
_THS_ALL_TTL = 600.0        # 历史 K 线盘中不变，10 分钟足够
_ths_today_cache = {"ts": 0.0, "date": "", "pts": []}
_THS_TODAY_TTL = 3.0


def _jsonp(raw):
    import re
    m = re.search(r"\((.*)\)\s*;?\s*$", raw or "", re.S)
    try:
        return json.loads(m.group(1)) if m else None
    except Exception:
        return None


def _parse_ths_line(obj) -> dict:
    """同花顺 line/*/all.js → {date: pts}。priceFactor=1000；volumn 为元/条。"""
    try:
        pf = float(obj.get("priceFactor") or 1000) or 1000.0
        prices = str(obj.get("price") or "").split(",")
        amts = str(obj.get("volumn") or "").split(",")
        dates = str(obj.get("dates") or "").split(",")
        years = []
        for y, n in (obj.get("sortYear") or []):
            try:
                years.extend([int(y)] * int(n))
            except (TypeError, ValueError):
                continue
        start_year = int(str(obj.get("start") or "")[:4] or 0)
        per_day = {}
        for i, ds in enumerate(dates):
            ds = str(ds).strip()
            if len(ds) < 8:
                continue
            try:
                y = years[i] if i < len(years) else start_year
                if y <= 0:
                    continue
                mm, dd, hh, mi = ds[0:2], ds[2:4], ds[4:6], ds[6:8]
                price = float(prices[i]) / pf
                amt = float(amts[i] or 0)
            except (IndexError, ValueError):
                continue
            per_day.setdefault(f"{y:04d}-{mm}-{dd}", []).append((f"{hh}{mi}", price, amt))
        # 不在解析层卡"每天 ≥30 点"：交给 `_kick_hist._clean` 统一判（5min 源 48 点/天）
        return {d: _norm_pts(v) for d, v in per_day.items() if v}
    except Exception:
        return {}


def _from_ths_all(days: int = 50) -> dict:
    """同花顺全A分钟历史：1min（~46 天）优先，502/空 ⇒ 5min（~200 天）。"""
    now = _time.time()
    if _ths_all_cache["data"] and (now - float(_ths_all_cache["ts"] or 0.0)) < _THS_ALL_TTL:
        return _ths_all_cache["data"]
    out = {}
    for typ in ("61", "31"):
        try:
            from core.market_data.http_pool import pooled_get
            raw = pooled_get("d.10jqka.com.cn", f"/v6/line/48_883957/{typ}/all.js",
                             10.0, _THS_HDR, encoding="utf-8")
            obj = _jsonp(raw)
            if isinstance(obj, dict):
                part = _parse_ths_line(obj)
                if part:
                    out = part
                    break
        except Exception:
            continue
    if out:
        _ths_all_cache.update({"ts": now, "data": out})
    return out or _ths_all_cache["data"]


def _from_ths_all_today():
    """同花顺全A 今日分时（`time/last.js`）→ (date, pts)。

    data 字段是 `时间,价,累计成交额,均价,累计量`；这里把**累计额差分成每分钟额**。
    """
    now = _time.time()
    if _ths_today_cache["pts"] and (now - float(_ths_today_cache["ts"] or 0.0)) < _THS_TODAY_TTL:
        return _ths_today_cache["date"], _ths_today_cache["pts"]
    try:
        from core.market_data.http_pool import pooled_get
        raw = pooled_get("d.10jqka.com.cn", _THS_ALL_TIME, 5.0, _THS_HDR, encoding="utf-8")
        d = _jsonp(raw) or {}
        o = (d.get(list(d)[0]) if d else {}) or {}
        day = str(o.get("date") or "")
        day = f"{day[:4]}-{day[4:6]}-{day[6:8]}" if len(day) >= 8 else ""
        rows, prev_amt = [], 0.0
        for seg in str(o.get("data") or "").split(";"):
            parts = str(seg).split(",")
            if len(parts) < 3:
                continue
            try:
                hhmm, price, cum = parts[0], float(parts[1]), float(parts[2])
            except ValueError:
                continue
            amt = max(0.0, cum - prev_amt)
            prev_amt = cum
            rows.append((hhmm, price, amt))
        pts = _norm_pts(rows)
        if pts:
            # 2026-12-02 实报：早盘 time/last.js 的 `date` 已滚到"今天"，但 data 仍是
            # **上一交易日全天**（240 点、末点 15:00）⇒ 会被当成今日画成一条走完的线。
            # 判据：末点时间晚于"此刻"超过 5 分钟 ⇒ 日期字段不可信，判无今日数据。
            try:
                _now_hhm = int(datetime.now().strftime("%H%M"))
                if int(pts[-1][0]) > _now_hhm + 5:
                    return "", []
            except Exception:
                pass
            _ths_today_cache.update({"ts": now, "date": day, "pts": pts})
            return day, pts
    except Exception:
        pass
    return _ths_today_cache["date"], _ths_today_cache["pts"]


# ---------------- A股平均股价：自采全市场均价（2026-12-02） ----------------
# 东财 47.800005（push2his）在盘中经常被风控整段断连 ⇒ 「A股平均股价」一条线一整天不动
# （owner 实报）。改为**自己算**：
#   · 每分钟取一次全市场腾讯快照（`quote_bus.get_market_snapshot`，分块直取、不写共享档），
#     均价 = 有价股票等权平均；成交额 = 全部成交额之和（与 TDX 880003 的额口径一致）；
#   · 历史分时仍来自 通达信 880003.lc1 / 东财 / 沉淀库，但**按日缩放到我们的日均价**
#     （本地日线全池收盘均值），保证"昨天收盘 → 今天第 1 分钟"不跳档。
_AVG_UNIVERSE = {"date": "", "codes": []}
_AVG_LIVE = {"date": "", "pts": {}, "cum_prev": 0.0, "ts": 0.0, "run": False}
_AVG_SAMPLE_SEC = 55.0
_avg_lock = _threading.Lock()
_AVG_TS_PREFIX = ("60", "68", "00", "30", "92")


def _avg_is_a(code: str) -> bool:
    c = str(code)
    return (len(c) == 6 and c.isdigit()
            and (c[:2] in _AVG_TS_PREFIX or c.startswith(("43", "83", "87", "88"))))


def _avg_in_session(now) -> bool:
    if now.weekday() >= 5:
        return False
    t = now.hour * 100 + now.minute
    return (930 <= t <= 1130) or (1300 <= t <= 1500)


def _avg_universe() -> list:
    """全 A 代码表（本地日线缓存目录 = 当前维护的全池；按日缓存）。"""
    day = _time.strftime("%Y-%m-%d")
    with _avg_lock:
        if _AVG_UNIVERSE["date"] == day and _AVG_UNIVERSE["codes"]:
            return list(_AVG_UNIVERSE["codes"])
    try:
        d = os.path.join(_ROOT, "t_io", "cache", "daily_kline")
        codes = [n[:-5] for n in os.listdir(d)
                 if n.endswith(".json") and not n.startswith("index_") and _avg_is_a(n[:-5])]
    except Exception:
        codes = []
    with _avg_lock:
        _AVG_UNIVERSE.update({"date": day, "codes": codes})
    return list(codes)


def _avg_from_snaps(snaps) -> tuple:
    """腾讯快照 → (等权均价, 全市场成交额_万元, 同口径昨收均价)。

    均价只算**当日有成交**的票（`vol_hand>0`）——停牌/退市票快照里仍是旧价，
    混进来会把均价拉低（实测 878 只陈旧档均价 11.4，全量均值 23.1 vs 活跃口径 25.3，
    与通达信 880003 的 24.85 更接近）。开盘前尚无成交（全 0）⇒ 退回全部有价票。
    第三项 = 同一批票的 `pre_close` 均值：用来把今日点位锚到历史序列的昨收水平
    （我们口径与通达信/东财的"平均股价"有约 7% 的系统差，不锚会在日界跳一档）。
    有效样本 <1000 视为取数失败。
    """
    prices, traded, bases, amt = [], [], [], 0.0
    for d in (snaps or {}).values():
        try:
            p = float(d.get("price") or 0)
        except (TypeError, ValueError):
            p = 0.0
        try:
            pc = float(d.get("pre_close") or 0)
        except (TypeError, ValueError):
            pc = 0.0
        if p > 0:
            prices.append(p)
            try:
                if float(d.get("vol_hand") or 0) > 0:
                    traded.append(p)
                    if pc > 0:
                        bases.append(pc)
            except (TypeError, ValueError):
                pass
        try:
            amt += float(d.get("amount_wan") or 0)
        except (TypeError, ValueError):
            pass
    use, use_base = traded, bases
    if len(traded) < 1000:              # 开盘前（全 0 成交）⇒ 退回全部有价票
        use = prices
        use_base = [float(d.get("pre_close") or 0) for d in (snaps or {}).values()
                    if float(d.get("price") or 0) > 0]
        use_base = [x for x in use_base if x > 0]
    if len(use) < 1000:
        return None, 0.0, 0.0
    base = (sum(use_base) / len(use_base)) if use_base else 0.0
    return sum(use) / len(use), amt, base


_AVG_ANCHOR = {"date": "", "close": 0.0}


def _avg_prev_hist_close() -> float:
    """历史序列**最后一个交易日**的收盘价（当天只算一次）。

    来源：通达信 880003.lc1 / 沉淀库（取日期最新者）。用来把今日自采点位锚到
    历史序列的昨收水平——两边"平均股价"的股票池定义不同（我们全 A 活跃口径 vs
    通达信口径），不锚会在日界出现一档跳变。
    """
    day = _time.strftime("%Y-%m-%d")
    if _AVG_ANCHOR["date"] == day:
        return float(_AVG_ANCHOR["close"] or 0.0)
    best_d, best_px = "", 0.0
    try:
        for d, pts in (_from_tdx("sh880003", 5) or {}).items():
            if d < day and pts:
                px = float(pts[-1][1]) / 1000.0
                if d > best_d and px > 0:
                    best_d, best_px = d, px
    except Exception:
        pass
    try:
        for d, pts in (_store_load("sh880003") or {}).items():
            if d < day and pts and len(pts) >= 5:
                px = float(pts[-1][1]) / 1000.0
                if d > best_d and px > 0:
                    best_d, best_px = d, px
    except Exception:
        pass
    _AVG_ANCHOR.update({"date": day, "close": best_px})
    return best_px


def _kick_avg_sample() -> None:
    """后台单飞采一枪（每分钟一次）。"""
    with _avg_lock:
        if _AVG_LIVE["run"]:
            return
        _AVG_LIVE["run"] = True

    def _bg():
        try:
            from core.market_data.quote_bus import get_market_snapshot
            snaps = get_market_snapshot(_avg_universe(), chunk_size=600)
            mean, cum, base_px = _avg_from_snaps(snaps)
            if mean is None:
                return
            # 锚到历史序列昨收（消除两套"平均股价"股票池定义约 7% 的系统差）
            _anc = _avg_prev_hist_close()
            if _anc > 0 and base_px > 0:
                mean = mean * (_anc / base_px)
            now = datetime.now()
            day = now.strftime("%Y-%m-%d")
            hhm = int(now.strftime("%H%M"))
            with _avg_lock:
                if _AVG_LIVE["date"] != day:
                    _AVG_LIVE.update({"date": day, "pts": {}, "cum_prev": 0.0})
                amt = max(0.0, cum - float(_AVG_LIVE["cum_prev"] or 0.0))
                _AVG_LIVE["pts"][hhm] = [mean, amt]
                _AVG_LIVE["cum_prev"] = cum
                _AVG_LIVE["ts"] = _time.time()
                pts = [[k, int(round(v[0] * 1000)), int(round(v[1]))]
                       for k, v in sorted(_AVG_LIVE["pts"].items())]
            # 自采均价从开盘就开始攒 ⇒ 门槛放宽到 5 点（进程中途重启也少丢一段）
            _store_save("sh880003", day, pts, min_pts=5)
        except Exception:
            pass
        finally:
            with _avg_lock:
                _AVG_LIVE["run"] = False
    _threading.Thread(target=_bg, daemon=True, name="im-avg-price").start()


def _avg_live_today():
    """今日 A股平均股价分时 → (date, pts)。采样过期且盘中 ⇒ 踢一枪后台采样。"""
    now = datetime.now()
    day = now.strftime("%Y-%m-%d")
    with _avg_lock:
        pts = dict(_AVG_LIVE["pts"]) if _AVG_LIVE["date"] == day else {}
        stale = (_time.time() - float(_AVG_LIVE["ts"] or 0.0)) > _AVG_SAMPLE_SEC
    if stale and _avg_in_session(now):
        _kick_avg_sample()
    if pts:
        return day, [[int(k), int(round(v[0] * 1000)), int(round(v[1]))]
                     for k, v in sorted(pts.items())]
    # 进程重启 / 采样尚未满 30 点：用沉淀库里的今日分时兜底
    raw = _store_load("sh880003").get(day) or []
    return day, raw


_SPECIAL_HIST = {
    "sh880003": lambda days: _from_em_avg(5),
    "sh880008": lambda days: _from_ths_all(days),
}


_ts = {"pro": None, "dead": False, "ts": 0.0}


def _ts_pro():
    """tushare pro_api 单例（失败缓存 10 分钟，别每拍重试）。"""
    if _ts["dead"] and _time.time() - float(_ts["ts"] or 0) < 600:
        return None
    if _ts["pro"] is None:
        try:
            import tushare as ts
            _ts["pro"] = ts.pro_api()
        except Exception:
            _ts["dead"] = True
            _ts["ts"] = _time.time()
            return None
    return _ts["pro"]


def _ts_code(code):
    return code[2:] + (".SH" if str(code).startswith("sh") else ".SZ")


def _ts_fetch_range(code, start, end):
    """tushare 指定区间 1min → {date: pts}；失败 → {}。"""
    pro = _ts_pro()
    if pro is None:
        return {}
    try:
        df = pro.stk_mins(ts_code=_ts_code(code), freq="1min",
                          start_date=start.strftime("%Y-%m-%d 09:00:00"),
                          end_date=end.strftime("%Y-%m-%d 15:30:00"))
        if df is None or not len(df):
            return {}
        _t = df["trade_time"].astype(str)
        _hm = _t.str[11:16]
        out = {}
        for d, sub in df.groupby(_t.str[:10]):
            pts = _norm_pts(zip(_hm.loc[sub.index].tolist(),
                                sub["close"].tolist(), sub["amount"].tolist()))
            if pts:
                out[str(d)] = pts
        return out
    except Exception:
        return {}


_lctd_cache = {"ts": 0.0, "val": ""}


def _last_completed_trading_day():
    """上一已完成交易日（读指数日线缓存，零网络）。结果缓存 300s（原来每次都要读盘 ~1.2s）。"""
    _n = _time.time()
    if _lctd_cache["val"] and (_n - float(_lctd_cache["ts"] or 0)) < 300.0:
        return _lctd_cache["val"]
    try:
        rows = (_daily_rows("sh000001"))
        ds = [str(r.get("date"))[:10] for r in rows if r.get("date")]
        today = _time.strftime("%Y-%m-%d")
        prior = [d for d in ds if d < today]
        _v = prior[-1] if prior else ""
        _lctd_cache.update({"ts": _n, "val": _v})
        return _v
    except Exception:
        return ""


def _from_tushare(code, days):
    """tushare `stk_mins` → {date: pts}（长区间**并行**分段拉取，2026-11-27 提速）。

    tushare 单次最多 8000 行（≈33 个交易日）；100 天要 4~5 段。原来串行逐段推，
    三指数要 6~10s（owner：「100 天加载过慢」）。现在按**固定日历窗口**并发拉取再合并，
    墙钟≈最慢一段（~1-2s）。
    """
    pro = _ts_pro()
    if pro is None:
        return {}
    try:
        from datetime import timedelta
        from concurrent.futures import ThreadPoolExecutor
        ts_code = code[2:] + (".SH" if str(code).startswith("sh") else ".SZ")
        want = max(3, int(days) + 2)
        n_win = min(6, max(1, (want + 35) // 36 + 1))     # 每窗 ≈29 个交易日（少发请求）
        wins, end = [], datetime.now()
        for _ in range(n_win):
            st = end - timedelta(days=42)
            wins.append((st, end))
            end = st - timedelta(days=1)

        def _one(w):
            st, en = w
            try:
                df = pro.stk_mins(ts_code=ts_code, freq="1min",
                                  start_date=st.strftime("%Y-%m-%d 09:00:00"),
                                  end_date=en.strftime("%Y-%m-%d 15:30:00"))
                if df is None or not len(df):
                    return {}
                _t = df["trade_time"].astype(str)
                _hm = _t.str[11:16]
                out = {}
                for d, sub in df.groupby(_t.str[:10]):
                    pts = _norm_pts(zip(_hm.loc[sub.index].tolist(),
                                        sub["close"].tolist(), sub["amount"].tolist()))
                    if pts:
                        out[str(d)] = pts
                return out
            except Exception:
                return {}

        merged = {}
        with ThreadPoolExecutor(max_workers=min(3, n_win)) as ex:
            for part in ex.map(_one, wins):
                for d, pt in (part or {}).items():
                    merged.setdefault(d, pt)
        return merged
    except Exception:
        _ts["ts"] = _time.time()
        return {}


_HIST_DISK_DIR = os.path.join(_ROOT, "t_io", "cache", "intraday_hist")


def _store_complete_days(code):
    """本地 store（腾讯 `minute/query`，金额与新浪/日线同口径）里**已完成**的完整日。

    2026-12-07：多日分时的"累计较昨日"被 tushare/GM 的低估金额带偏（见
    `_calibrate_daily_amounts` 注释）。store 里每个完整日有 241 点（09:30~15:00），
    这里只取日期早于今天且点数 ≥235 的，避免把今天的半截分时当成历史日。
    """
    out = {}
    try:
        today_s = _time.strftime("%Y-%m-%d")
        for d, pts in (_store_load(code) or {}).items():
            if str(d) < today_s and pts and len(pts) >= 235:
                out[str(d)] = pts
    except Exception:
        return {}
    return out


def _calibrate_daily_amounts(code, days_map):
    """按**日线成交额**把已完成日的分钟金额缩放到当天总量；返回 (days_map, changed)。

    背景（2026-12-07 owner 实报「多日分时的量能和多窗口看盘的矛盾」）：
    分钟源口径并不统一 —— 本地 store（腾讯 minute/query）、新浪、日线与真实成交额
    一致；而 `intraday_hist` 沉淀库里 tushare/GM 的**指数**分钟金额实测只有真实
    成交额的 ~43%（12-04：2248 亿 vs 日线 5241 亿 / 腾讯 5181 亿）。多日分时把
    "历史日(tushare/GM)"与"今日 tail(腾讯)"直接相减 ⇒ 「累计较昨日」恒偏正（伪放量），
    而多窗口看盘两天都走腾讯 m5 成交量 ⇒ 显示缩量，两个窗口方向相反。
    以日线成交额为锚逐日等比例缩放（只改金额，不改价格与分钟网格），把两侧拉回
    同一口径；日线缓存里**没有 amount 的标的（个股）自动跳过**。
    """
    try:
        today_s = _time.strftime("%Y-%m-%d")
        want = {}
        for r in (_daily_rows(code) or []):
            d = str(r.get("date") or "")[:10]
            try:
                a = float(r.get("amount") or 0)
                v = float(r.get("volume") or 0)
            except (TypeError, ValueError):
                a, v = 0.0, 0.0
            # 锚点体检（2026-12-07）：中证1000 的日线缓存里 amount 被写成了 volume
            # （两者逐位相同：245,765,387）⇒ 直接当锚会把分钟金额缩到 2 亿（真实 ~2000 亿）。
            # 指数的 amount 是元、volume 是手 ⇒ 正常情况下 amount / volume ≈ 价×100 >> 1；
            # amount ≤ volume 一律判废，宁可不校准。
            if d and d < today_s and a > 0 and (v <= 0 or a > v):
                want[d] = a
        if not want:
            return days_map, False
        changed = False
        for d, pts in list(days_map.items()):
            a = want.get(d)
            if not a or not pts:
                continue
            s = sum(float(p[2] or 0) for p in pts) * 1e4      # 万元 → 元
            if s <= 0:
                continue
            k = a / s
            if abs(k - 1.0) <= 0.005:                          # 已对齐（<0.5%）就不动
                continue
            days_map[d] = [[p[0], p[1], int(round(float(p[2] or 0) * k))] for p in pts]
            changed = True
        return days_map, changed
    except Exception:
        return days_map, False


def _hist_disk_load(code, days):
    """分钟历史盘缓存：{date: pts}（**可跨日**——已完成交易日的分钟数据不可变）。

    只有"深度不够"才判废；隔天不判废，由 `_fetch_hist` 只补缺失的最近几天（1 个 tushare 请求）。
    """
    try:
        fp = os.path.join(_HIST_DISK_DIR, f"{code}.json")
        with open(fp, "r", encoding="utf-8") as f:
            d = json.load(f)
        if int(d.get("days_built") or 0) < int(days):
            return {}
        return d.get("data") or {}
    except Exception:
        return {}


def _hist_disk_save(code, days, data):
    try:
        os.makedirs(_HIST_DISK_DIR, exist_ok=True)
        fp = os.path.join(_HIST_DISK_DIR, f"{code}.json")
        tmp = fp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"built_date": _time.strftime("%Y-%m-%d"),
                       "days_built": int(days), "data": data}, f)
        os.replace(tmp, fp)
    except Exception:
        pass


def _fetch_hist(code, days):
    """合并：沉淀库 + 通达信 + GM(短) + tushare + 新浪(短) → ({date: pts}, src_days)。"""
    merged = {}
    src_days = {}
    # 2026-12-02：合成标的（A股平均股价 / 全A指数）走专属源，不碰 GM/tushare/新浪
    _special = _SPECIAL_HIST.get(code)
    if _special is not None:
        try:
            today_s = _time.strftime("%Y-%m-%d")
            merged.update(_hist_disk_load(code, days) or {})
            merged.update(_store_load(code))
            merged.update(_from_tdx(code, days))
            merged.update(_special(days) or {})
            merged = {d: p for d, p in merged.items() if d < today_s and p}
            if merged:
                _hist_disk_save(code, len(merged), merged)
            return merged, {"special": len(merged)}
        except Exception:
            return {}, {}
    # 盘缓存优先（同一交易日、深度够）⇒ 秒回；否则从它作为基底继续补
    _disk = _hist_disk_load(code, days)
    # 2026-12-07：腾讯 store 的完整日**覆盖**沉淀库同一天（两者金额口径不同，
    # 见 `_calibrate_daily_amounts`），再把所有已完成日校准到日线成交额。
    _tencent = _store_complete_days(code)
    if _disk or _tencent:
        _base = dict(_disk or {})
        if _tencent:
            _base.update(_tencent)
            src_days["store"] = len(_tencent)
        if _disk:
            src_days["disk"] = len(_disk)
        # hist 契约**不含今天**（今天走实时 tail）；旧版沉淀库可能存过今天半截 ⇒ 先剔除。
        _today_s = _time.strftime("%Y-%m-%d")
        _base = {d: p for d, p in _base.items() if str(d) < _today_s and p}
        _base, _chg = _calibrate_daily_amounts(code, _base)
        if _chg:
            _hist_disk_save(code, len(_base), _base)
        _last_done = _last_completed_trading_day()
        # 深度也要够：store 只有最近几天，若只按"覆盖到上一交易日"就秒回，
        # 100 天视图会只剩 6 天（2026-12-07 重建中证1000缓存时实测）。
        if _base and _last_done and max(_base) >= _last_done and len(_base) >= int(days):
            return _base, src_days     # 秒回：深度够且已覆盖到上一交易日
        if _disk:
            _newest = max(_disk)
            # 只补 (newest, 今天) 的缺口 —— 通常只有 1~2 个交易日，1 个 tushare 请求
            try:
                from datetime import timedelta
                _st = datetime.strptime(_newest, "%Y-%m-%d") + timedelta(days=1)
                _gap = _ts_fetch_range(code, _st, datetime.now())
                if _gap:
                    _base.update(_gap)
                    src_days["tushare_gap"] = len(_gap)
            except Exception:
                pass
            # 缺口来自 tushare（金额口径同样偏低）⇒ 再校准一次；并剔除今天的半截。
            _today_s = _time.strftime("%Y-%m-%d")
            _base = {d: p for d, p in _base.items() if str(d) < _today_s and p}
            _base, _chg2 = _calibrate_daily_amounts(code, _base)
            if _chg2 or _chg:
                _hist_disk_save(code, len(_base), _base)
            return _base, src_days
    store = _store_complete_days(code)
    if store:
        merged.update(store)
        src_days["store"] = len(store)
    tdx = _from_tdx(code, days)
    if tdx:
        src_days["tdx"] = len(tdx)
        merged.update(tdx)          # 本地通达信：快、但可能陈旧 ⇒ 后面权威源覆盖
    # 2026-11-27 提速：深历史上限 60 天以上时跳过 GM（限流窗可达 4.5s）——tushare 更深；
    # 新浪只有 5 天，只服务短区间。
    gm = _from_gm(code, days) if (_is_index(code) and int(days) <= 60) else {}
    if gm:
        src_days["gm"] = len(gm)
        merged.update(gm)           # GM 权威，覆盖沉淀库
    tsd = _from_tushare(code, days)
    if tsd:
        src_days["tushare"] = len(tsd)
        merged.update(tsd)          # tushare：最深历史（单次 8000 行≈34 天，长区间分段拉取）
    sina = _from_sina(code) if int(days) <= 10 else {}
    if sina:
        src_days["sina"] = len(sina)
        merged.update(sina)         # 新浪覆盖（同为分钟成交额口径）
    # 契约：hist **不含今天**（今天由实时 tail 单独给）；store 里可能有今天的半截，
    # 混进来会让 get_cached 把 live tail 丢掉（`today_date <= prev_date` 分支）。
    _today_s = _time.strftime("%Y-%m-%d")
    merged = {d: p for d, p in merged.items() if str(d) < _today_s and p}
    merged, _chg = _calibrate_daily_amounts(code, merged)
    if _chg or not (src_days.get("disk") and len(merged) >= int(days)):
        _hist_disk_save(code, len(merged), merged)
    return merged, src_days


# ---------------- 今日（腾讯分时，强实时） ----------------
_dma_cache = {}          # code -> {"ts", "mas": {date: [ma5, ma13, ma21]}}


_daily_refresh_run = set()
_daily_rows_cache = {}      # code -> {ts, rows}（2026-11-29：磁盘单次读 ~1.2s，4 个指数就会拖到 ~10s）
_DAY_ROWS_TTL = 600.0


def _daily_rows(code):
    """日线历史（本地缓存优先，零网络）：指数读 index_*.json，个股读 <code>.json。

    2026-11-29：指数日线缓存可能停更（新加的 中证1000 就停在 09-28）⇒ 日均线整段画不出来。
    这里发现指数末根早于「上一完成交易日」时，**后台**补一次（js_api 线程绝不同步出网），
    下一拍就能算 MA。
    """
    import os as _os
    _now0 = _time.time()
    _hit = _daily_rows_cache.get(code)
    if _hit and (_now0 - float(_hit.get("ts") or 0)) < _DAY_ROWS_TTL:
        return _hit["rows"]
    name = f"index_{code}.json" if _is_index(code) else f"{str(code)[-6:]}.json"
    fp = _os.path.join(_ROOT, "t_io", "cache", "daily_kline", name)
    try:
        with open(fp, "r", encoding="utf-8") as f:
            rows = (json.load(f) or {}).get("rows") or []
    except Exception:
        return []
    _daily_rows_cache[code] = {"ts": _now0, "rows": rows}
    if rows and _is_index(code):
        _last = str(rows[-1].get("date") or "")[:10]
        _done = _last_completed_trading_day()
        if _done and _last < _done and code not in _daily_refresh_run:
            _daily_refresh_run.add(code)

            def _bg(_c=code):
                try:
                    from core.market_data.facade import get_provider
                    from core.market_data.tencent_provider import save_index_daily_cache
                    _today = datetime.now().strftime("%Y-%m-%d")
                    _df = get_provider().index_daily(
                        _c, days=800, end_date=_today)
                    if _df is not None and not _df.empty:
                        save_index_daily_cache(
                            _c, _df, source=_df.attrs.get("source"),
                            end_date=_today, forming_date=_today)
                        _dma_cache.pop(_c, None)
                except Exception:
                    pass
                finally:
                    _daily_refresh_run.discard(_c)
            _threading.Thread(target=_bg, daemon=True, name="idx-daily-refresh").start()
    return rows


def _daily_mas(code, days=_MAX_DAYS + 5):
    """日线 MA5/13/21/34/55（2026-11-25 owner：多日分时里画日均线，不同颜色；
    2026-11-26 追加 34 日线；2026-11-27 追加 55 日线）。

    用本地日线缓存的收盘价算；结果按 (code) 缓存 10 分钟。
    返回 {date: [ma5, ma13, ma21, ma34, ma55]}（只回最近 days+2 个交易日）。
    """
    now = _time.time()
    hit = _dma_cache.get(code)
    if hit and (now - float(hit.get("ts") or 0.0)) < 600.0:
        return hit["mas"]
    rows = _daily_rows(code)
    closes, dates = [], []
    for r in rows:
        try:
            c = float(r.get("close") or 0)
            d = str(r.get("date") or "")[:10]
        except Exception:
            continue
        if c > 0 and len(d) == 10:
            closes.append(c)
            dates.append(d)
    out = {}
    n = len(closes)
    for i in range(n):
        v = []
        for w in (5, 13, 21, 34, 55):
            if i + 1 >= w:
                seg = closes[i + 1 - w: i + 1]
                v.append(round(sum(seg) / w, 3))
            else:
                v.append(None)
        out[dates[i]] = v
    if len(out) > days:
        keep = sorted(out)[-days:]
        out = {d: out[d] for d in keep}
    _dma_cache[code] = {"ts": now, "mas": out}
    return out


_ma5flag_cache = {}      # code -> (ts, flag)


def _ma5_flag_calc(code, price=None):
    """日线 MA5「走平/走平上翘」判定（与 gui._ma5_flag **同口径**，供多日分时上色用）。

    走平 = 最近 4 个完成日 MA5 振幅 ≤2.0%；上翘 = 今日斜率 ≥+0.15%/日 且此前 3 日净变化 ≤2.0%。
    读本地日线缓存，60s 记忆。
    """
    now = _time.time()
    hit = _ma5flag_cache.get(code)
    if hit and (now - float(hit[0] or 0.0)) < 60.0:
        return hit[1]
    try:
        rows = _daily_rows(code)
        dates = [str(r.get("date"))[:10] for r in rows if r.get("date")]
        cl = [float(r.get("close") or 0) for r in rows]
        today = _time.strftime("%Y-%m-%d")
        if dates and dates[-1] == today:
            dates, cl = dates[:-1], cl[:-1]
        if len(cl) < 10:
            return {}
        ma5c = [sum(cl[i - 4:i + 1]) / 5.0 for i in range(4, len(cl))]
        if len(ma5c) < 4:
            return {}
        px = float(price) if price else cl[-1]
        today_ma5 = (sum(cl[-4:]) + px) / 5.0
        prev4 = ma5c[-4:]
        avg = sum(prev4) / len(prev4)
        flat_range = (max(prev4) - min(prev4)) / avg * 100 if avg > 0 else 999.0
        slope1 = ((today_ma5 - ma5c[-1]) / ma5c[-1] * 100) if ma5c[-1] else 0.0
        slope3 = ((ma5c[-1] - ma5c[-4]) / ma5c[-4] * 100) if ma5c[-4] else 0.0
        if flat_range <= 2.0 and slope1 >= 0.15 and slope3 <= 2.0:
            state = "flat_turn_up"
        elif flat_range <= 2.0 and abs(slope1) < 0.15:
            state = "flat"
        elif slope1 >= 0.15:
            state = "up"
        elif slope1 <= -0.15:
            state = "down"
        else:
            state = ""
        out = {"state": state, "ma5": round(today_ma5, 3),
               "slope1": round(slope1, 3), "flat_range": round(flat_range, 3)}
    except Exception:
        out = {}
    _ma5flag_cache[code] = (now, out)
    return out


# ---------------- 实时末点（2026-12-02：「多日分时要支持实时显示」） ----------------
# 分钟线源最快也是 1 分钟一个新点。这里用**秒级快照**刷新"今日最后一个点"的价格：
#   · 指数/个股：腾讯批量快照（quote_bus 出网腿；4 个指数一次请求）
#   · sh880008：同花顺 realhead（48_883957，字段 "10"=现价）
#   · sh880003：用自己的全市场均价采样器最新值（约 1 分钟一更新）
# js_api 只读内存；取数在后台单飞线程。
_LIVE = {"ts": 0.0, "px": {}}
_live_run = {"run": False}
_LIVE_TTL = 2.0


def _kick_live(codes) -> None:
    if _live_run["run"]:
        return
    _live_run["run"] = True

    def _bg():
        try:
            px = {}
            normal = [c for c in (codes or []) if c not in ("sh880003", "sh880008")]
            if normal:
                try:
                    from core.market_data.quote_bus import get_market_snapshot
                    # ⚠️ 快照返回的键是**裸 6 位**（`snapshot_auction` 去掉了 sh/sz 前缀），
                    # 而这里的展示码带前缀 ⇒ 必须按裸码回查、再以请求码落到 px。
                    snaps = get_market_snapshot(normal, chunk_size=600) or {}
                    for req in normal:
                        base = req[2:] if req[:2].lower() in ("sh", "sz", "bj") else req
                        d = snaps.get(base) or snaps.get(str(base).upper()) or {}
                        try:
                            p = float(d.get("price") or 0)
                        except (TypeError, ValueError):
                            p = 0.0
                        if p > 0:
                            px[req] = p
                except Exception:
                    pass
            if "sh880008" in (codes or []):
                try:
                    from core.market_data.http_pool import pooled_get
                    raw = pooled_get("d.10jqka.com.cn", "/v6/realhead/48_883957/last.js",
                                     4.0, _THS_HDR, encoding="utf-8")
                    # realhead 的载荷是 {"items": {"10": 现价, ...}}（不是按代码分组）
                    o = (_jsonp(raw) or {}).get("items") or {}
                    p = float(o.get("10") or 0)
                    if p > 0:
                        px["sh880008"] = p
                except Exception:
                    pass
            if "sh880003" in (codes or []):
                with _avg_lock:
                    pts = _AVG_LIVE.get("pts") or {}
                    if pts:
                        px["sh880003"] = float(sorted(pts.items())[-1][1][0])
            with _lock:
                _LIVE["px"].update(px)
                _LIVE["ts"] = _time.time()
        except Exception:
            pass
        finally:
            _live_run["run"] = False
    _threading.Thread(target=_bg, daemon=True, name="im-live-px").start()


def _hm_ord(hh: int) -> int:
    """HHMM → 自 09:30 起的交易分钟序号（午休不计）；非法值返回 0。"""
    try:
        h, m = int(hh) // 100, int(hh) % 100
    except (TypeError, ValueError):
        return 0
    base = (h - 9) * 60 + m - 30
    if h >= 13:
        base -= 90
    return base


def _fetch_today(code):
    # 2026-12-02：两个合成标的的今日 tail（腾讯/新浪无对应代码）
    if code == "sh880003":
        # 2026-12-02：改用**自采全市场均价**（东财 push2his 盘中常被风控 ⇒ 整条线不动）
        return _avg_live_today()
    if code == "sh880008":
        return _from_ths_all_today()
    best_day, best_pts = None, []
    try:
        from core.market_data.tencent_provider import TencentProvider
        df = TencentProvider().index_minute(code)
        if df is not None and len(df):
            _t = df["time"].astype(str)
            day = str(_t.iloc[-1])[:10] if len(_t) else ""
            rows = list(zip(_t.str[11:16].tolist(), df["close"].tolist(), df["amount"].tolist()))
            best_day, best_pts = day, _norm_pts(rows)
    except Exception:
        pass
    # 2026-12-02 实报「其它指数一直不更新」：腾讯 minute/query 偶发整段只剩一根占位
    # （09:30 那根，且开盘前就带未来时间）、或盘中停更几分钟 ⇒ 用新浪 1min 兜底择优。
    _now = datetime.now()
    try:
        if best_pts and _hm_ord(int(best_pts[-1][0])) > _hm_ord(int(_now.strftime("%H%M"))) + 5:
            best_day, best_pts = None, []        # 未来时间点 ⇒ 占位/昨日数据，不算今日
    except Exception:
        pass
    _stale = False
    try:
        _stale = _avg_in_session(_now) and best_pts and (
            _hm_ord(int(_now.strftime("%H%M"))) - _hm_ord(int(best_pts[-1][0])) > 4)
    except Exception:
        _stale = False
    if len(best_pts) <= 2 or _stale:
        try:
            from core.market_data import sina_index
            sdf = sina_index.fetch_index_minutes(code, scale=1, datalen=300)
            if sdf is not None and len(sdf):
                per = _parse_hist_df(sdf)
                _today = datetime.now().strftime("%Y-%m-%d")
                spts = per.get(_today) or []
                if len(spts) > len(best_pts):
                    best_day, best_pts = _today, spts
        except Exception:
            pass
    # 腾讯 mkline m1（含未收盘根；与"个股分钟实时源"同一条腿）
    try:
        if _avg_in_session(_now) and len(best_pts) <= 2:
            from core.market_data.tencent_provider import minute_kline
            mdf = minute_kline(code, "m1", 600)
            if mdf is not None and len(mdf):
                t = (_parse_hist_df(mdf) or {}).get(_now.strftime("%Y-%m-%d")) or []
                if len(t) > len(best_pts):
                    best_day, best_pts = _now.strftime("%Y-%m-%d"), t
    except Exception:
        pass
    # 最后兜底：掘金 60s 指数分钟（仅盘中且前两个源仍不够时；GM 有限流窗，别在盘前打）
    try:
        if _avg_in_session(_now) and len(best_pts) <= 2:
            _today = _now.strftime("%Y-%m-%d")
            g = (_from_gm(code, 2) or {}).get(_today) or []
            if len(g) > len(best_pts):
                best_day, best_pts = _today, g
    except Exception:
        pass
    return best_day, best_pts


# ---------------- 后台刷新 ----------------
def _kick_hist(code, days):
    if code in _hist_run:
        return
    _hist_run.add(code)

    def _bg():
        try:
            today_s = _time.strftime("%Y-%m-%d")

            def _clean(m):
                # 2026-12-02：门槛 100 → 30 —— 全A 的 1min 源 502 时会退 5min（48 点/天），
                # 不放松会把整天下掉；1min 源（~241 点）不受影响。
                return {d: p for d, p in (m or {}).items() if d < today_s and len(p) >= 30}

            # 阶段 1（2026-11-27 提速）：先发布**本地**（沉淀库 + 通达信 lc1，毫秒级），
            # 让 100 天视图立刻有一版；阶段 2 网络全量到达再覆盖（sig 变化 ⇒ 前端自动刷新）。
            _quick = dict(_store_load(code))
            _quick.update(_from_tdx(code, days))
            _quick = _clean(_quick)
            if _quick:
                _qsig = f"{max(_quick)}|{len(_quick)}|{min(int(days), len(_quick))}"
                with _lock:
                    _hist[code] = {"ts": _time.time(), "days": _quick, "sig": _qsig,
                                   "src": {"local": len(_quick)},
                                   "want": min(int(days), len(_quick))}

            got, srcs = _fetch_hist(code, days)
            if got:
                got = _clean(got)
                if got:
                    sig = f"{max(got)}|{len(got)}|{days}"
                    with _lock:
                        # `want` 记录拉取深度：缓存命中还要求 want ≥ 本次请求，
                        # 否则"先开 5 天→再点 100 天"会继续用 33 天的浅缓存。
                        _hist[code] = {"ts": _time.time(), "days": got, "sig": sig,
                                       "src": srcs, "want": int(days)}
        except Exception:
            pass
        finally:
            _hist_run.discard(code)
    _threading.Thread(target=_bg, daemon=True, name=f"im-hist-{code}").start()


def _kick_today(code):
    if code in _today_run:
        return
    _today_run.add(code)

    def _bg():
        try:
            day, pts = _fetch_today(code)
            if pts:
                _store_save(code, day, pts)     # 沉淀库：日积月累支持 20 天
                with _lock:
                    _today[code] = {"ts": _time.time(), "date": day, "pts": pts}
        except Exception:
            pass
        finally:
            _today_run.discard(code)
    _threading.Thread(target=_bg, daemon=True, name=f"im-today-{code}").start()


def _ds_pts(pts, f):
    """按**交易分钟序号**等宽合桶（f=1 原样返回）。用于长区间（100 天）压缩 payload。

    用 hhmm 推分钟序号（09:30=0 … 11:30=120，13:00=121 … 15:00=241），
    桶边界对每一天都一致 ⇒ 前端"今日 vs 昨日同一时刻"的量能对比仍然逐桶对得上。
    """
    if f <= 1 or not pts:
        return pts

    def _ord(hh):
        h, m = hh // 100, hh % 100
        base = (h - 9) * 60 + m - 30
        if h >= 13:
            base -= 90                  # 午休 11:30~13:00 不计入
        return base

    out, cur, last = [], None, None
    for p in pts:
        try:
            o = _ord(int(p[0])) // f
        except Exception:
            continue
        if o != cur:
            if last is not None:
                out.append(last)
            cur = o
            last = [p[0], p[1], p[2]]
        else:
            last = [p[0], p[1], last[2] + p[2]]     # 价取桶内最后一分钟，额求和
    if last is not None:
        out.append(last)
    return out


def get_cached(days=5, hist_sig=None, codes=None, labels=None, depths=None):
    """js_api 用：只读内存 + 后台刷新（零网络）。

    codes 省略 ⇒ 三大指数；个股/ETF 传 ["sh600584"] 这类带市场前缀的码。
    labels = {code: 名称}（前端把 K 线窗里的名称带过来；缺省回落内置名/代码）。
    """
    try:
        days = max(1, min(int(days or 5), _MAX_DAYS))
    except Exception:
        days = 5
    per_sig = hist_sig if isinstance(hist_sig, dict) else {}
    labels = labels if isinstance(labels, dict) else {}
    depths = depths if isinstance(depths, dict) else {}
    # 长区间压缩：>40 天 → 每 2 分钟一桶；>70 天 → 每 3 分钟一桶。
    # （100 天 1 分钟 = 三指数 ~72k 点、~1.5MB，过 pywebview 串行桥会超时/卡死 ⇒
    #   owner 2026-11-27 报"指数 100 天没看到"的根因就是它。）
    _dsf = 3 if days > 70 else (2 if days > 40 else 1)
    if codes:
        _want = []
        for c in codes:
            c = str(c or "").strip().split("_")[0]
            if len(c) >= 8 and c[:2].lower() in ("sh", "sz", "bj") and c[2:].isdigit():
                _want.append(c)
        _pairs = [(c, labels.get(c) or labels.get(c[2:]) or c) for c in _want]
    else:
        _pairs = list(_INDICES)
    now = _time.time()
    # 实时末点：秒级快照（背景单飞）；js_api 只读内存
    with _lock:
        _live_px_map = dict(_LIVE.get("px") or {})
        _live_ts = float(_LIVE.get("ts") or 0.0)
    if _pairs and (now - _live_ts) > _LIVE_TTL:
        _kick_live([c for c, _ in _pairs])
    items, warming = {}, False
    for code, name in _pairs:
        with _lock:
            h = _hist.get(code)
            t = _today.get(code)
        # 2026-12-02：深度要求同步 +1（展示 days 天 + 1 天昨日基准）
        h_ok = (bool(h) and (now - float(h.get("ts") or 0.0)) < _HIST_TTL
                and int(h.get("want") or 0) >= days + 1)
        if not h_ok:
            warming = True
            _kick_hist(code, days + 1)
        t_ok = bool(t) and (now - float(t.get("ts") or 0.0)) < _TODAY_TTL
        if not t_ok:
            _kick_today(code)
        hist_days = (h or {}).get("days") or {}
        # 2026-12-02：**多发一天基准日**。只显示 days 天时（尤其 days=1），最后一天
        # 若没有前一日，"量能 vs 昨日同分钟"就整段为空（owner 实报）。
        # 前端只画最近 days 天，但 prevIdx 建在全量 all 上 ⇒ 多带一天即可拿到基准。
        dates = sorted(hist_days)[-(days + 1):]
        sig = (h or {}).get("sig") or ""
        # 前端报"当前本地深度"：不足 ⇒ 必须重发（2026-11-27 实报：100 天只有 1 个点，
        # 就是 sig 看起来一致而前端其实已清空 _imHist）
        _front_depth = int(depths.get(code) or 0)
        send_hist = bool(dates) and (str(per_sig.get(code) or "") != sig
                                     or _front_depth < len(dates))
        t_pts = (t or {}).get("pts") or []
        today_date = (t or {}).get("date") or ""
        prev_date = dates[-1] if dates else ""
        if today_date and prev_date and today_date <= prev_date:
            t_pts, today_date = [], ""
        as_of = ""
        if t_pts:
            _h0 = t_pts[-1][0]
            as_of = f"{_h0 // 100:02d}:{_h0 % 100:02d}"
        # 日线 MA5/13/21（多日分时里按天画横线；不同颜色）
        _dm = _daily_mas(code)
        _show_dates = list(dates) + ([today_date] if t_pts else [])
        dmas = {d: _dm[d] for d in _show_dates if d in _dm}
        _last_px = None
        if t_pts:
            _last_px = t_pts[-1][1] / 1000.0
        elif hist_days and dates:
            _last_px = hist_days[dates[-1]][-1][1] / 1000.0
        items[code] = {
            "name": name,
            "ma5flag": _ma5_flag_calc(code, _last_px),
            "hist_sig": sig,
            "hist": ([{"date": d, "pts": _ds_pts(hist_days[d], _dsf)} for d in dates]
                     if send_hist else None),
            "gran": _dsf,                    # >1 = 每 gran 分钟一桶（长区间压缩）
            "prev_date": prev_date,
            "today_date": today_date,
            "today": _ds_pts(t_pts, _dsf),
            "as_of": as_of,
            # 2026-12-02：实时末点价（前端把"今日最后一个点"的价换成它，做到秒级动）
            "live_px": _live_px_map.get(code),
            "dmas": dmas,
            # 展示深度：多带的那一天是基准日，不算进"可用天数"
            "avail_days": min(len(dates) + (1 if t_pts else 0), days),
            "src_days": (h or {}).get("src") or {},
        }
    return {"items": items, "days": days, "max_days": _MAX_DAYS, "warming": warming}
