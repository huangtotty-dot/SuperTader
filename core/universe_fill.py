# -*- coding: utf-8 -*-
"""补齐「通达信仍有交易但日线缓存/watchlist 缺失」的股票（2026-12-30）。

背景：主升浪 `build_followup` 遍历 `t_io/cache/daily_kline/*.json`，而
`stock_hunter/watchlist_concept.json` 与日线缓存都漏了少数仍在交易的股票
（网络安全板块 688201 信安世纪、300290 荣科科技等 172 只活跃代码，多为 ST/退市整理）。
ST/风险股保持排除（与 watchlist 历史口径一致）；非 ST 缺失股：
  1. 用 `MarketFacade.daily(days=800)` 拉前复权日线（写缓存，成交量=手）；
  2. 用腾讯 qt 批量快照补当日 bar（已按板块归一为手：688 的 vol_hand 是股 ⇒ /100）；
  3. 登记 EOD 证明；watchlist 只补名称（不贴概念/板块，避免影响猎手/板块轮动选股池）。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

from core.utils import write_json_atomic

_BASE = Path(__file__).resolve().parents[1]
CACHE_DIR = _BASE / "t_io" / "cache" / "daily_kline"
WATCHLIST = _BASE / "stock_hunter" / "watchlist_concept.json"


def _is_st(name):
    return "ST" in str(name or "").upper()


def _snapshot_today_row(code, snap, target_date):
    """腾讯竞价快照 → 当日缓存行（手）；非当日/无价返回 None。"""
    if not isinstance(snap, dict):
        return None
    if str(snap.get("ts_date") or "")[:10] != str(target_date)[:10]:
        return None
    px = float(snap.get("price") or 0)
    if px <= 0:
        return None
    vh = float(snap.get("vol_hand") or 0)
    if vh <= 0:
        return None   # 停牌/无成交不伪造当日 bar
    vol_hands = (vh / 100.0) if str(code).startswith(("688", "689")) else vh
    return {"date": str(target_date)[:10],
            "open": float(snap.get("open") or px),
            "close": px,
            "high": float(snap.get("high") or px),
            "low": float(snap.get("low") or px),
            "volume": vol_hands,
            "amount": float(snap.get("amount_wan") or 0) * 1e4,
            "src": "tencent_quote"}


def _read_watchlist(path):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def fill_missing_stocks(codes, target_date, snaps=None, cache_dir=None,
                        watchlist_path=None, include_st=False, dry=False,
                        days=800):
    """补齐给定代码的日线缓存（+watchlist 仅名称）；返回逐只状态列表。"""
    from core.market_data import get_provider
    cache_dir = Path(cache_dir or CACHE_DIR)
    watchlist_path = Path(watchlist_path or WATCHLIST)
    target_date = str(target_date)[:10]
    snaps = snaps if snaps is not None else {}
    prov = get_provider()
    out = []
    wl = _read_watchlist(watchlist_path)
    wl_changed = False
    for code in codes:
        code = str(code).split("_")[0].zfill(6)
        snap = snaps.get(code)
        name = (snap or {}).get("name") or ((wl.get(code) or {}).get("name") or "")
        if not include_st and _is_st(name):
            out.append({"code": code, "name": name, "status": "skipped_st"})
            continue
        fp = cache_dir / f"{code}.json"
        try:
            df = prov.daily(code, days=days)
        except Exception as e:
            out.append({"code": code, "name": name,
                        "status": f"provider_error:{type(e).__name__}"})
            continue
        if df is None or getattr(df, "empty", True):
            out.append({"code": code, "name": name, "status": "provider_empty"})
            continue
        # provider（gm/tencent）在失败/成功路径上可能已写缓存；统一读回 payload
        if fp.exists():
            try:
                payload = json.loads(fp.read_text(encoding="utf-8"))
            except Exception:
                payload = {}
        else:
            payload = {}
        rows = payload.get("rows") or []
        if not rows:
            rows = [{"date": str(r.date)[:10], "open": float(r.open), "close": float(r.close),
                     "high": float(r.high), "low": float(r.low), "volume": float(r.volume)}
                    for r in df.itertuples()]
        # 补当日 snapshot 行（统一为手；并做一次量级自检）
        today_row = _snapshot_today_row(code, snap, target_date)
        if today_row is not None:
            if rows and str(rows[-1].get("date"))[:10] == target_date:
                rows[-1] = today_row
            else:
                rows.append(today_row)
        last_date = str(rows[-1].get("date") or "")[:10] if rows else ""
        if last_date != target_date:
            out.append({"code": code, "name": name, "status": f"no_today_bar:last={last_date}"})
            continue
        # 当日量与快照核对（防 100 倍单位错；新拉历史整段同错时按比例缩放）
        if today_row is not None and today_row.get("volume", 0) > 0 and snap is not None:
            exp = today_row["volume"]
            got = float(rows[-1].get("volume") or 0)
            if got > 0 and (got / exp >= 20 or got / exp <= 0.05):
                factor = 1.0 / 100.0 if got / exp >= 20 else 100.0
                for r in rows:
                    if float(r.get("volume") or 0) > 0:
                        r["volume"] = float(r["volume"]) * factor
        payload = payload if payload else {}
        payload.update({"date": target_date, "forming": [], "rows": rows,
                        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S") +
                        " universe_fill"})
        verified = set(str(x)[:10] for x in (payload.get("eod_verified") or []))
        verified.add(target_date)
        payload["eod_verified"] = sorted(verified)
        srcs = dict(payload.get("eod_source") or {})
        srcs[target_date] = "universe_fill_tencent_quote"
        payload["eod_source"] = srcs
        payload["eod_verified_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not dry:
            cache_dir.mkdir(parents=True, exist_ok=True)
            if fp.exists():
                # 已存在文件先备份再写（理论上仅补缺，防御性）
                bak = cache_dir / f"_bak_universe_fill_{datetime.now():%Y%m%d_%H%M}"
                bak.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, bak / fp.name)
            write_json_atomic(str(fp), payload)
            if name and code not in wl:
                wl[code] = {"name": name, "category": "", "concept": "",
                            "primary_source": "manual_supplement",
                            "sector": "", "sector_type": "",
                            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
                wl_changed = True
        out.append({"code": code, "name": name, "status": "filled",
                    "rows": len(rows), "source": str(getattr(df, "attrs", {}).get("source") or "")})
    if wl_changed and not dry:
        bak = watchlist_path.parent / f"watchlist_concept.json.bak_universe_fill_{datetime.now():%Y%m%d_%H%M}"
        try:
            shutil.copy2(watchlist_path, bak)
        except Exception:
            pass
        write_json_atomic(str(watchlist_path), wl, indent=1)
    return out
