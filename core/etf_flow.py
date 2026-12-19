# -*- coding: utf-8 -*-
"""core/etf_flow.py — 全市场 ETF 资金流向面板数据（2026-12-17 新增「资金面」tab）。

数据源（公开、免鉴权，均走 http_pool.pooled_get）：
  · 东财 push2 `api/qt/clist/get`：场内 ETF 实时快照
    fs=b:MK0021,b:MK0022,b:MK0023,b:MK0024（全市场 ETF，约 1700 只）
    字段：f12 代码 / f14 名称 / f2 最新价 / f3 涨跌幅 / f6 成交额(元) /
          f20 总市值(元，≈份额×价) / f62 主力净流入(元) / f184 主力净占比(%) /
          f66/f72/f78/f84 超大/大/中/小单净流入(元) / f164 5日主力净额 / f174 10日主力净额 /
          f297 数据日期 / f124 更新时间
  · 每日历史：本机逐日归档（t_io/cache/etf_flow/panel.json 的 history，按数据日覆盖当日）。
    东财公开接口没有「全市场 ETF 每日主力净额合计」的历史序列，只能从今天起逐日累积。

口径：
  · 主力净流入 = 超大单 + 大单（东财口径，二级市场成交方向，不是基金申赎）
  · 分类 = 按基金名称关键词粗分类（货币/债券/商品/跨境/宽基/策略/行业主题），
    仅供分组统计，不是官方分类；「股票型ETF」= 宽基+策略+行业主题。
  · 金额单位：对前端下发 亿元；内部聚合用元再统一换算。

缓存：内存 + 磁盘 SWR。`get_panel(ttl)` 只读内存/磁盘、永不阻塞；
过期或冷启动时后台单飞线程全量拉取（17 页 × ~0.7s ≈ 10~12s），主线程不碰网络。
"""
from __future__ import annotations

import json
import math
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

_ROOT = Path(__file__).resolve().parents[1]
_CACHE_DIR = _ROOT / "t_io" / "cache" / "etf_flow"
_CACHE_FILE = _CACHE_DIR / "panel.json"
_HOLDINGS_FILE = _ROOT / "t_io" / "state" / "holdings_manual.json"

_EM_HOST = "push2.eastmoney.com"
_EM_HOST_FALLBACK = "push2delay.eastmoney.com"
_EM_FIELDS = ("f12,f14,f2,f3,f6,f20,f38,f62,f184,"
              "f66,f69,f72,f75,f78,f81,f84,f87,"
              "f164,f165,f174,f175,f297,f124")
_EM_FS = "b:MK0021,b:MK0022,b:MK0023,b:MK0024"
_EM_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
    "Referer": "https://data.eastmoney.com/",
}
_PAGE_SIZE = 100
_PAGE_SLEEP = 0.18          # 东财 push2 有 IP 限流；17 页串行 + 间隔，避免 502/断连
_MAX_PAGES = 30

CATS = ("宽基", "行业主题", "策略", "债券", "货币", "商品", "跨境")
STOCK_CATS = ("宽基", "行业主题", "策略")

_LOCK = threading.Lock()
_MEM = {
    "payload": None,
    "ts": 0.0,
    "running": False,
    "error": "",
    "progress": {"done": 0, "total": 0},
    "disk_loaded": False,
}


def _num(v) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0


def classify(name: str, code: str = "") -> str:
    """按名称关键词粗分类（仅用于分组统计，非官方分类）。"""
    n = str(name or "")
    if any(k in n for k in ("货币", "添益", "快线", "日利", "保证金", "现金", "理财")):
        return "货币"
    if any(k in n for k in ("债", "国开", "政金", "城投", "信用", "利率", "短融")):
        return "债券"
    if any(k in n for k in ("黄金", "白银", "豆粕", "原油", "商品", "能源化工")):
        return "商品"
    if any(k in n for k in ("港", "恒生", "恒指", "中概", "纳指", "标普", "道琼斯", "日经",
                            "德国", "法国", "东南亚", "亚太", "海外", "全球", "QDII",
                            "中韩", "沙特", "美国", "欧洲", "英国", "印度", "越南", "巴西")):
        return "跨境"
    if any(k in n for k in ("红利", "低波", "价值", "成长", "质量", "央企", "国企",
                            "自由现金流", "现金流", "ESG", "基本面")):
        return "策略"
    if any(k in n for k in ("沪深300", "中证300", "中证500", "中证1000", "中证2000",
                            "中证A500", "中证A50", "中证800", "中证100", "中证200",
                            "A500", "A50", "上证50", "上证180", "上证380", "上证指数",
                            "科创50", "科创100", "科创综指", "科创200", "科创创业",
                            "创业板", "深证100", "深证成指", "双创", "北证50",
                            "中证全指", "全指", "富时", "MSCI", "中证A", "沪深")):
        return "宽基"
    return "行业主题"


def _norm_row(r: dict) -> dict:
    code = str(r.get("f12") or "").strip()
    name = str(r.get("f14") or "").strip() or code
    return {
        "code": code,
        "name": name,
        "cat": classify(name, code),
        "price": round(_num(r.get("f2")), 3),
        "pct": round(_num(r.get("f3")), 2),
        "amount": _num(r.get("f6")),
        "scale": _num(r.get("f20")),
        "net": _num(r.get("f62")),
        "net_pct": round(_num(r.get("f184")), 2),
        "net5": _num(r.get("f164")),
        "net5_pct": round(_num(r.get("f165")), 2),
        "net10": _num(r.get("f174")),
        "net10_pct": round(_num(r.get("f175")), 2),
        "super": _num(r.get("f66")),
        "big": _num(r.get("f72")),
        "mid": _num(r.get("f78")),
        "small": _num(r.get("f84")),
        "data_date": str(r.get("f297") or ""),
    }


def normalize_rows(raw_rows) -> list:
    out = []
    seen = set()
    for r in raw_rows or []:
        if not isinstance(r, dict):
            continue
        row = _norm_row(r)
        if not row["code"] or row["code"] in seen:
            continue
        seen.add(row["code"])
        out.append(row)
    return out


def _agg(rows) -> dict:
    """一组 ETF（内部元单位）→ 汇总（亿元，两位小数）。"""
    n = len(rows)
    net = sum(r["net"] for r in rows)
    net5 = sum(r["net5"] for r in rows)
    net10 = sum(r["net10"] for r in rows)
    amount = sum(r["amount"] for r in rows)
    scale = sum(r["scale"] for r in rows)
    return {
        "n": n,
        "net": round(net / 1e8, 2),
        "net5": round(net5 / 1e8, 2),
        "net10": round(net10 / 1e8, 2),
        "amount": round(amount / 1e8, 2),
        "scale": round(scale / 1e8, 2),
        "pos": sum(1 for r in rows if r["net"] > 0),
        "neg": sum(1 for r in rows if r["net"] < 0),
        "up": sum(1 for r in rows if r["pct"] > 0),
        "down": sum(1 for r in rows if r["pct"] < 0),
    }


def _view_row(r: dict) -> dict:
    return {
        "code": r["code"], "name": r["name"], "cat": r["cat"],
        "price": r["price"], "pct": r["pct"],
        "net": round(r["net"] / 1e8, 2), "net_pct": r["net_pct"],
        "net5": round(r["net5"] / 1e8, 2), "net10": round(r["net10"] / 1e8, 2),
        "amount": round(r["amount"] / 1e8, 2), "scale": round(r["scale"] / 1e8, 2),
    }


def _pick_ranking_rows(rows, watch_codes=None) -> list:
    """排行表只下发头部并集（约 200 行），避免每次轮询把 1700 行全推过桥。"""
    picked = {}

    def add(items, n):
        for r in items[:n]:
            picked[r["code"]] = r

    add(sorted(rows, key=lambda r: -r["net"]), 60)
    add(sorted(rows, key=lambda r: r["net"]), 60)
    add(sorted(rows, key=lambda r: -r["amount"]), 35)
    add(sorted(rows, key=lambda r: -r["scale"]), 35)
    add(sorted(rows, key=lambda r: -r["pct"]), 25)
    add(sorted(rows, key=lambda r: r["pct"]), 25)
    add(sorted(rows, key=lambda r: -r["net5"]), 20)
    add(sorted(rows, key=lambda r: r["net5"]), 20)
    add(sorted(rows, key=lambda r: -r["net10"]), 20)
    add(sorted(rows, key=lambda r: r["net10"]), 20)
    if watch_codes:
        ws = set(watch_codes)
        for r in rows:
            if r["code"] in ws:
                picked[r["code"]] = r
    out = [_view_row(r) for r in sorted(picked.values(), key=lambda r: -r["net"])]
    return out


def _compact_summary(s: dict) -> dict:
    return {k: s.get(k) for k in ("net", "net5", "net10", "amount", "scale",
                                  "pos", "neg", "up", "down", "n")}


def build_payload(raw_rows, history_days=None, *, watch_codes=None,
                  updated_at=None, asof=None) -> dict:
    """纯函数：原始 ETF 行 + 旧历史 → 前端载荷（不含网络/文件）。"""
    rows = normalize_rows(raw_rows)
    if not rows:
        return {"available": False, "error": "未取到 ETF 数据", "asof": "", "n_funds": 0,
                "summary_all": {}, "summary_stock": {}, "history": [],
                "categories_all": [], "categories_stock": [], "rows": []}
    asof = str(asof or "")
    if not asof:
        ds = [str(r.get("data_date") or "") for r in rows if str(r.get("data_date") or "").isdigit()]
        if ds:
            d0 = max(ds)[:8]
            asof = f"{d0[:4]}-{d0[4:6]}-{d0[6:8]}"
        else:
            asof = datetime.now().strftime("%Y-%m-%d")
    hist = {str(k): v for k, v in (history_days or {}).items()
            if isinstance(v, dict) and str(k)[:4].isdigit()}

    stock_rows = [r for r in rows if r["cat"] in STOCK_CATS]
    summary_all = _agg(rows)
    summary_stock = _agg(stock_rows)

    cats_all = []
    for c in CATS:
        sub = [r for r in rows if r["cat"] == c]
        if not sub:
            continue
        a = _agg(sub)
        a["name"] = c
        cats_all.append(a)
    cats_stock = [c for c in cats_all if c["name"] in STOCK_CATS]

    entry = {
        "all": _compact_summary(summary_all),
        "stock": _compact_summary(summary_stock),
    }
    hist[asof] = entry
    keep_keys = sorted(hist)[-400:]
    hist = {k: hist[k] for k in keep_keys}
    history = [{"date": k, "all": hist[k].get("all"), "stock": hist[k].get("stock")}
               for k in keep_keys[-260:]]

    return {
        "available": True,
        "source": "eastmoney",
        "asof": asof,
        "updated_at": updated_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "n_funds": len(rows),
        "n_stock": len(stock_rows),
        "summary_all": summary_all,
        "summary_stock": summary_stock,
        "history": history,
        "history_days": len(keep_keys),
        "categories_all": cats_all,
        "categories_stock": cats_stock,
        "rows": _pick_ranking_rows(rows, watch_codes=watch_codes),
    }


def _em_page(pn: int):
    params = {
        "pn": str(pn), "pz": str(_PAGE_SIZE), "po": "1", "np": "1",
        "fltt": "2", "invt": "2",
        "ut": "b2884a393a59ad64002292a3e90d46a5",
        "fid": "f12", "fs": _EM_FS, "fields": _EM_FIELDS,
    }
    path = "/api/qt/clist/get?" + urlencode(params)
    last = None
    for host in (_EM_HOST, _EM_HOST_FALLBACK):
        for attempt in range(3):
            try:
                from core.market_data.http_pool import pooled_get
                raw = pooled_get(host, path, timeout=8.0, headers=_EM_HEADERS, encoding="utf-8")
                obj = json.loads(raw)
                data = (obj or {}).get("data")
                if not isinstance(data, dict) or data.get("diff") is None:
                    raise ValueError("empty data")
                return data
            except Exception as e:      # 限流/断连：退避后重试；主/备集群都试
                last = e
                time.sleep(0.35 + attempt * 0.6)
    raise RuntimeError(f"东财 ETF 第 {pn} 页失败: {type(last).__name__}: {str(last)[:80]}")


def fetch_all_etf_rows(progress_cb=None):
    """后台线程专用：全量翻页拉 ETF 快照（17 页，约 10~12s，带退避重试）。"""
    rows = []
    total = 0
    first = _em_page(1)
    total = int(first.get("total") or 0)
    rows.extend(first.get("diff") or [])
    if progress_cb:
        progress_cb(len(rows), total)
    pages = min(_MAX_PAGES, max(1, math.ceil(total / _PAGE_SIZE))) if total else 1
    for pn in range(2, pages + 1):
        time.sleep(_PAGE_SLEEP)
        d = _em_page(pn)
        diff = d.get("diff") or []
        if not diff:
            break
        rows.extend(diff)
        if progress_cb:
            progress_cb(len(rows), total)
        if len(rows) >= total:
            break
    return rows, total


def _watch_codes() -> list:
    try:
        d = json.loads(_HOLDINGS_FILE.read_text(encoding="utf-8"))
        return [str(c).split("_")[0] for c, e in (d or {}).items()
                if isinstance(e, dict) and not str(c).startswith("_")]
    except Exception:
        return []


def _save_cache(ts: float, payload: dict) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"ts": ts, "payload": payload}, ensure_ascii=False,
                                  separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, _CACHE_FILE)
    except Exception:
        pass


def _load_cache_once() -> None:
    """读磁盘 last-good（只做一次；由 get_panel 在锁内调用）。"""
    with _LOCK:
        if _MEM["disk_loaded"]:
            return
        _MEM["disk_loaded"] = True
        try:
            if _CACHE_FILE.exists():
                obj = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
                pl = obj.get("payload") if isinstance(obj, dict) else None
                if isinstance(pl, dict) and pl.get("available") and pl.get("rows"):
                    _MEM["payload"] = pl
                    _MEM["ts"] = float(obj.get("ts") or 0.0)
        except Exception:
            pass


def _refresh_bg() -> None:
    try:
        def _prog(done, total):
            with _LOCK:
                _MEM["progress"] = {"done": int(done), "total": int(total)}

        raw_rows, _total = fetch_all_etf_rows(_prog)
        rows = normalize_rows(raw_rows)
        old_hist = {}
        with _LOCK:
            old_pl = _MEM.get("payload") or {}
        for h in (old_pl.get("history") or []):
            if isinstance(h, dict) and h.get("date"):
                old_hist[h["date"]] = {"all": h.get("all"), "stock": h.get("stock")}
        payload = build_payload(raw_rows, old_hist, watch_codes=_watch_codes(),
                                updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        if not payload.get("available") or not rows:
            raise RuntimeError("ETF 数据为空")
        ts = time.time()
        with _LOCK:
            _MEM["payload"] = payload
            _MEM["ts"] = ts
            _MEM["error"] = ""
        _save_cache(ts, payload)
    except Exception as e:
        with _LOCK:
            _MEM["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        with _LOCK:
            _MEM["running"] = False


def _kick_refresh() -> bool:
    with _LOCK:
        if _MEM.get("running"):
            return False
        _MEM["running"] = True
        _MEM["progress"] = {"done": 0, "total": 0}
    t = threading.Thread(target=_refresh_bg, daemon=True, name="etf-flow-refresh")
    t.start()
    return True


def get_panel(ttl: float = 180.0, force: bool = False) -> dict:
    """SWR：只读内存/磁盘立即返回；过期/冷启动/force 只踢后台单飞刷新。js_api 线程零网络。"""
    _load_cache_once()
    now = time.time()
    with _LOCK:
        payload = _MEM.get("payload")
        ts = float(_MEM.get("ts") or 0.0)
        running = bool(_MEM.get("running"))
        error = _MEM.get("error") or ""
        prog = dict(_MEM.get("progress") or {})
    if payload is None:
        if not running:
            _kick_refresh()
        return {"available": False, "warming": True, "error": error,
                "progress": prog, "source": "eastmoney", "refreshing": True}
    stale = (now - ts) >= float(ttl)
    kicked = False
    if (stale or force) and not running:
        kicked = _kick_refresh()
    with _LOCK:
        running = bool(_MEM.get("running"))
    out = dict(payload)
    out["stale"] = bool(stale or force)
    out["refreshing"] = bool(running or kicked)
    if error:
        out["refresh_error"] = error
    return out


def reset_mem_for_tests() -> None:
    """测试辅助：清空进程内缓存（不删磁盘）。"""
    with _LOCK:
        _MEM.update({"payload": None, "ts": 0.0, "running": False, "error": "",
                     "progress": {"done": 0, "total": 0}, "disk_loaded": True})
