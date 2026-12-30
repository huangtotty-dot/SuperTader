# -*- coding: utf-8 -*-
"""日线缓存成交量单位修复/审计（2026-12-30）。

事故：
  · `quote_daily_bar` 把腾讯 688 的「股」原样写进统一为「手」的缓存 ⇒ 608/609 只科创板当日行 ×100；
  · `normalize_rows` 旧版用最早 20 行中位数，叠加 `merge_daily_cache` 对整段 800 行归一 ⇒
    近期放量正常行被÷100；`deepen_daily` 又把修复好的今日行改坏（002212/002242/000795）。

口径（唯一）：
  · 缓存 `volume` 一律「手」；
  · 通达信 `.day` 经 `tdx_calibrate.read_tdx` 已是手；
  · `quote_bus.json` 的 `vol_hand` 对 688/689 是股、其余是手。

修复优先级：同行成交额反推 → 通达信同日量 → 当日 quote_bus 量。只改与参照相差
>20 倍或 <1/20 的明确单位错行；余量（复权/盘中快照差异）不动。
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from core.daily_units import fix_row_by_amount, volume_amount_ratio
from core import tdx_calibrate as _tc
from core.utils import write_json_atomic

_BASE = Path(__file__).resolve().parents[1]
CACHE_DIR = _BASE / "t_io" / "cache" / "daily_kline"
QUOTE_BUS = _BASE / "t_io" / "state" / "quote_bus.json"

_RATIO_HI = 20.0
_RATIO_LO = 1.0 / 20.0


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return v if v > 0 else 0.0


def _bad_ratio(v, ref):
    return ref > 0 and v > 0 and (v / ref >= _RATIO_HI or v / ref <= _RATIO_LO)


def _read_tdx_tail(fp, tail):
    """只读通达信 `.day` 末 `tail` 条（日更快速核对用），返回 {date: 手}。"""
    import struct
    try:
        b = fp.read_bytes()
    except Exception:
        return {}
    n = len(b) // 32
    start = max(0, n - int(tail))
    out = {}
    for i in range(start, n):
        try:
            dd, o, h, l, cl, amt, v, r = struct.unpack("<IIIIIfii", b[i * 32:(i + 1) * 32])
        except Exception:
            continue
        if not (19900101 < dd < 21000101):
            continue
        out[f"{dd // 10000:04d}-{dd // 100 % 100:02d}-{dd % 100:02d}"] = v / 100.0
    return out


def load_tdx_volumes(code, tdx_home=None, tail=None):
    """该股通达信 `.day` → {date: 手}；无文件返回空 dict。

    `tail` 给定时只读末尾 N 条（盘前/日更快照核对），不解析全历史。
    """
    try:
        fp = _tc.tdx_path(code, Path(tdx_home) if tdx_home else _tc.DEFAULT_TDX_HOME)
        if not fp:
            return {}
        if tail:
            m = _read_tdx_tail(fp, tail)
            if m:
                return {d: v for d, v in m.items() if _num(v) > 0}
        return {r["date"]: float(r["volume"]) for r in _tc.read_tdx(fp)
                if _num(r.get("volume")) > 0}
    except Exception:
        return {}


def load_quote_bus(path=QUOTE_BUS):
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _quote_hands(code, quote_entry, target_date):
    """quote_bus 当日快照 → 手；非当日/缺字段返回 None。"""
    q = (quote_entry or {}).get("q") if isinstance(quote_entry, dict) else None
    if not isinstance(q, dict):
        return None
    if str(q.get("ts_date") or "")[:10] != str(target_date)[:10]:
        return None
    vh = _num(q.get("vol_hand"))
    if vh <= 0:
        return None
    return vh / 100.0 if str(code).startswith(("688", "689")) else vh


def repair_payload(code, payload, target_date, tdx_vols=None, quote_entry=None,
                   recent_rows=None):
    """就地修正一个缓存 payload；返回 (changed_rows, evidence_price_ok)。

    changed_rows: [(date, old_vol, new_vol, reason)]
    `recent_rows` 给定时只检查末尾 N 行（15:12 扫描前快速门禁用），历史全量默认 None。
    """
    rows = payload.get("rows") or []
    tdx_vols = tdx_vols or {}
    q_hands = _quote_hands(code, quote_entry, target_date)
    q = (quote_entry or {}).get("q") if isinstance(quote_entry, dict) else None
    changes = []
    scan_rows = rows[-int(recent_rows):] if recent_rows else rows
    for r in scan_rows:
        if not isinstance(r, dict):
            continue
        dt = str(r.get("date") or "")[:10]
        v = _num(r.get("volume"))
        # 1) 通达信同日量（历史重叠日；权威不复权手数）
        tv = _num(tdx_vols.get(dt))
        if tv > 0 and _bad_ratio(v, tv):
            old = r.get("volume")
            r["volume"] = round(tv, 2)
            changes.append((dt, old, r["volume"], "tdx"))
            v = _num(r.get("volume"))
        # 2) 当日 quote_bus（仅当日快照；688 已归一为手）
        if dt == str(target_date)[:10] and q_hands and _bad_ratio(v, q_hands):
            old = r.get("volume")
            r["volume"] = round(q_hands, 2)
            changes.append((dt, old, r["volume"], "quote_bus"))
            v = _num(r.get("volume"))
        # 3) 行内成交额反推（今日修复行都带 amount；不依赖历史量级）
        ratio = volume_amount_ratio(r)
        if ratio is not None and (ratio >= _RATIO_HI or ratio <= _RATIO_LO):
            old = r.get("volume")
            if fix_row_by_amount(r):
                changes.append((dt, old, r.get("volume"), "amount"))
    # 今日收盘价与 quote_bus 是否吻合（用于恢复 eod_verified 的证据判断）
    price_ok = False
    if q_hands and q:
        last = rows[-1] if rows else {}
        if (str(last.get("date") or "")[:10] == str(target_date)[:10]
                and _num(last.get("close")) > 0 and _num(q.get("price")) > 0):
            price_ok = abs(last["close"] / q["price"] - 1.0) <= 0.002
    return changes, price_ok


def _restore_eod_proof(payload, target_date, price_ok):
    rows = payload.get("rows") or []
    if not rows:
        return False
    last = rows[-1]
    dt = str(last.get("date") or "")[:10]
    if dt != str(target_date)[:10]:
        return False
    # 已有证明不重复写；只有当日行来自 tencent_quote 修复或 quote_bus 价量吻合才补证明
    verified_now = False
    if last.get("src") == "tencent_quote" or price_ok:
        raw = payload.get("eod_verified") or []
        if isinstance(raw, dict):
            verified = {str(k)[:10] for k, v in raw.items() if v}
        else:
            verified = {str(x)[:10] for x in raw}
        if dt not in verified:
            verified.add(dt)
            payload["eod_verified"] = sorted(verified)
            sources = dict(payload.get("eod_source") or {})
            if dt not in sources:
                sources[dt] = "volume_unit_repair_20261230"
                payload["eod_source"] = sources
            if not payload.get("eod_verified_at"):
                payload["eod_verified_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            verified_now = True
        payload["forming"] = [x for x in (payload.get("forming") or [])
                              if str(x)[:10] != dt]
    return verified_now


def repair_all(cache_dir=None, target_date=None, codes=None, dry=False,
               tdx_home=None, quote_bus_path=QUOTE_BUS, limit=0, recent_rows=None):
    """扫描并修复日线缓存成交量单位；返回统计 dict。

    `recent_rows` 给定时只检查每只股票末尾 N 行，并用通达信尾部 N+10 条做参照
    （用于 15:12 策略扫描前的快速门禁）；不给则全历史核对（盘后深度核验）。
    """
    root = Path(cache_dir or CACHE_DIR)
    target_date = str(target_date or datetime.now().strftime("%Y-%m-%d"))[:10]
    quotes = load_quote_bus(quote_bus_path)
    files = []
    if codes:
        for c in codes:
            cc = str(c).split("_")[0].zfill(6)
            if not cc.startswith(("00", "30", "60", "68")):
                continue
            fp = root / f"{cc}.json"
            if fp.exists():
                files.append(fp)
    else:
        # 只核对策略宇宙的 A 股（00/30/60/68）。ETF（51/58/15/…）与北交所（92…）
        # 在通达信 .day 与缓存中的量纲/口径不同，不能套用本模块的「手」核对逻辑。
        files = sorted(p for p in root.glob("*.json")
                       if p.stem.isdigit() and p.stem.startswith(("00", "30", "60", "68")))
    if limit:
        files = files[:int(limit)]
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    bak = (root / f"_bak_volume_repair_{stamp}") if not dry else None
    stats = {"target_date": target_date, "files": len(files), "changed_files": 0,
             "changed_rows": 0, "eod_restored": 0, "write_err": 0,
             "recent_rows": int(recent_rows) if recent_rows else None,
             "by_reason": {}, "samples": [], "bak_dir": str(bak) if bak else None,
             "missing_tdx": 0}
    tdx_tail = max(30, int(recent_rows) + 10) if recent_rows else None
    for fp in files:
        code = fp.stem
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        tdx_vols = load_tdx_volumes(code, tdx_home, tail=tdx_tail)
        if not tdx_vols:
            stats["missing_tdx"] += 1
        changes, price_ok = repair_payload(code, payload, target_date, tdx_vols,
                                           quotes.get(code), recent_rows=recent_rows)
        eod_added = _restore_eod_proof(payload, target_date, price_ok)
        if not changes and not eod_added:
            continue
        stats["changed_files"] += 1
        stats["changed_rows"] += len(changes)
        if eod_added:
            stats["eod_restored"] += 1
        for dt, old, new, why in changes:
            stats["by_reason"][why] = stats["by_reason"].get(why, 0) + 1
            if len(stats["samples"]) < 20:
                stats["samples"].append({"code": code, "date": dt, "old": old,
                                         "new": new, "why": why})
        if dry:
            continue
        try:
            if bak is not None:
                bak.mkdir(parents=True, exist_ok=True)
                shutil.copy2(fp, bak / fp.name)
            if changes:
                payload["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S") + \
                    " volume_unit_repair"
            write_json_atomic(str(fp), payload)
        except Exception:
            stats["write_err"] += 1
    return stats


def audit_today_rows(target_date, cache_dir=None, quote_bus_path=QUOTE_BUS):
    """只读核验目标日股票行的数据质量（供每日复盘/盘后巡检）。

    检查项：
      1. 今日行数量（股票缓存中末行==target_date 的只数）；
      2. 行内 amount/price 与 volume 同量级（差 ≥20 倍即 unit_bad）；
      3. 与当日 quote_bus 新鲜快照的 close/volume 一致性；
      4. 缺失 amount 的今日行数（信息项，不直接判失败）。
    """
    root = Path(cache_dir or CACHE_DIR)
    target = str(target_date)[:10]
    quotes = load_quote_bus(quote_bus_path)
    quote_fresh_n = sum(
        1 for v in quotes.values()
        if isinstance(v, dict) and isinstance(v.get("q"), dict)
        and str(v["q"].get("ts_date") or "")[:10] == target)
    today_rows = 0
    unit_bad = []
    quote_bad = []
    missing_amt = 0
    bad_vol = 0
    for fp in sorted(root.glob("*.json")):
        c = fp.stem
        if not (len(c) == 6 and c.isdigit() and not c.startswith("index_")):
            continue
        if not c.startswith(("00", "30", "60", "68")):
            continue
        try:
            payload = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        rows = payload.get("rows") or []
        if not rows:
            continue
        r = rows[-1] if isinstance(rows[-1], dict) else None
        if not r or str(r.get("date") or "")[:10] != target:
            continue
        today_rows += 1
        v = _num(r.get("volume"))
        if v <= 0:
            bad_vol += 1
        ratio = volume_amount_ratio(r)
        if ratio is None:
            missing_amt += 1
        elif ratio >= _RATIO_HI or ratio <= _RATIO_LO:
            if len(unit_bad) < 12:
                unit_bad.append({"code": c, "date": target, "ratio": round(ratio, 4),
                                 "volume": r.get("volume"), "amount": r.get("amount")})
        entry = quotes.get(c)
        q = entry.get("q") if isinstance(entry, dict) else None
        if isinstance(q, dict) and str(q.get("ts_date") or "")[:10] == target:
            qv = _num(q.get("vol_hand"))
            exp = qv / 100.0 if c.startswith(("688", "689")) else qv
            if exp > 0 and v > 0:
                vr = v / exp
                if vr > 1.5 or vr < 0.67:
                    if len(quote_bad) < 12:
                        quote_bad.append({"code": c, "kind": "volume",
                                          "cache": v, "quote": exp,
                                          "ratio": round(vr, 4)})
            qp = _num(q.get("price"))
            cp = _num(r.get("close"))
            if qp > 0 and cp > 0 and abs(cp / qp - 1.0) > 0.005:
                if len(quote_bad) < 12:
                    quote_bad.append({"code": c, "kind": "close",
                                      "cache": cp, "quote": qp})
    return {
        "target_date": target,
        "universe_files": sum(1 for _ in root.glob("*.json")),
        "today_rows_n": today_rows,
        "unit_bad_n": len(unit_bad),
        "unit_bad_samples": unit_bad,
        "quote_mismatch_n": len(quote_bad),
        "quote_mismatch_samples": quote_bad,
        "amount_missing_n": missing_amt,
        "bad_volume_n": bad_vol,
        "quote_fresh_n": quote_fresh_n,
    }


def active_missing_from_cache(cache_dir=None, tdx_home=None, min_date=None):
    """通达信显示活跃（末行>=min_date）但日线缓存缺失的代码列表。

    默认放宽到最近 5 个自然日（通达信盘后常晚一天更新当日 `.day`）。
    """
    root = Path(cache_dir or CACHE_DIR)
    have = {p.stem for p in root.glob("*.json") if p.stem.isdigit()}
    home = Path(tdx_home) if tdx_home else _tc.DEFAULT_TDX_HOME
    from datetime import timedelta
    target = str(min_date or (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d"))[:10]
    missing = set()
    for mk in ("sz", "sh"):
        d = home / "vipdoc" / mk / "lday"
        if not d.exists():
            continue
        for fp in d.glob("*.day"):
            code = fp.stem[2:]
            if not (len(code) == 6 and code.isdigit()
                    and code.startswith(("00", "30", "60", "68"))):
                continue
            if code in have:
                continue
            try:
                b = fp.read_bytes()[-32:]
                import struct
                dd = struct.unpack("<I", b[:4])[0]
                ds = f"{dd // 10000:04d}-{dd // 100 % 100:02d}-{dd % 100:02d}"
            except Exception:
                continue
            if ds >= target:
                missing.add(code)
    return sorted(missing)
