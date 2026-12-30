# -*- coding: utf-8 -*-
"""每日数据质量门禁（2026-12-30 接入盘后 EOD / 每日复盘）。

两个时点（都在 main.py 的盘后 EOD 链里）：
  · prescan   15:12 今日行修复后（策略 15:15 首扫之前）：
      轻量修复最近 `EOD_PRESCAN_ROWS` 行（含今日行 amount/quote 校验），
      结果写入 `t_io/state/data_quality_{date}.json`，失败会阻塞今日行修复门与复盘/扫描；
  · post_tdx  15:40 通达信校准 + deepen + forming 修复之后：
      深度核对最近 `EOD_POST_TDX_ROWS` 行（历史 100 倍单位错）+ 今日行审计 + 缺口审计，
      写入同一状态文件的 `post_tdx` 段；发现修复只告警/留痕，不自动改写当日已发布扫描。

`data_quality_{date}.json` 也被 daily_review.py（每日复盘）与 freshness_patrol 消费。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from core.utils import write_json_atomic

_BASE = Path(__file__).resolve().parents[1]
STATE_DIR = _BASE / "t_io" / "state"
EOD_PRESCAN_ROWS = 12
EOD_POST_TDX_ROWS = 160


def state_fp(target_date, state_dir=None):
    root = Path(state_dir or STATE_DIR)
    return root / f"data_quality_{str(target_date)[:10]}.json"


def _read_json(fp):
    try:
        d = json.loads(Path(fp).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _scan_summary(target_date, state_dir=None):
    """读取双策略当日 scan_latest 摘要（只读；用于复盘判断 universe/pool/signal 是否合理）。"""
    root = Path(state_dir or STATE_DIR)
    out = {}
    for name, rel in (("main_wave", "main_wave/scan_latest.json"),
                      ("sector_rotation", "sector_rotation_ma5/scan_latest.json")):
        d = _read_json(root / rel)
        if not d:
            out[name] = None
            continue
        diag = d.get("diagnostics") if isinstance(d.get("diagnostics"), dict) else {}
        out[name] = {
            "as_of": d.get("as_of"),
            "generated_at": d.get("generated_at"),
            "as_of_ok": str(d.get("as_of") or "")[:10] == str(target_date)[:10],
            "diagnostics": diag,
            "signal_n": diag.get("signal_n", diag.get("n_selected")),
        }
    return out


def _watchlist_missing(cache_dir=None, watchlist_path=None):
    """watchlist 内应有日线缓存的 A 股却缺文件的代码（真正的缺口）。"""
    if not watchlist_path:
        return []
    try:
        wl = json.loads(Path(watchlist_path).read_text(encoding="utf-8"))
        if not isinstance(wl, dict):
            return []
        root = Path(cache_dir or (_BASE / "t_io" / "cache" / "daily_kline"))
        have = {p.stem for p in root.glob("*.json") if p.stem.isdigit()}
        return sorted(c for c in wl
                      if isinstance(c, str) and len(c) == 6 and c.isdigit()
                      and c.startswith(("00", "30", "60", "68")) and c not in have)
    except Exception:
        return []


def _prev_quality(target_date, state_dir=None):
    """找上一个交易日的质量状态（用于「新出现缺口」增量告警，避免每天刷 170 只 ST）。"""
    root = Path(state_dir or STATE_DIR)
    files = []
    try:
        files = sorted(p for p in root.glob("data_quality_*.json")
                       if p.stem.replace("data_quality_", "") < str(target_date)[:10])
    except Exception:
        return {}
    for p in reversed(files):
        d = _read_json(p)
        q = d.get("latest") or d.get("post_tdx") or d.get("prescan")
        if isinstance(q, dict) and q.get("date"):
            return q
    return {}


def run_daily_quality(target_date, mode="prescan", repair=True,
                      recent_rows=None, cache_dir=None, quote_bus_path=None,
                      state_dir=None, tdx_home=None, scan_state_dir=None,
                      watchlist_path=None):
    """执行一次数据质量核对（可选先修复），写状态文件；不抛给调用方以外层兜底。"""
    from core import daily_volume_repair as dvr

    target = str(target_date)[:10]
    if recent_rows is None:
        recent_rows = (EOD_PRESCAN_ROWS if mode == "prescan" else EOD_POST_TDX_ROWS)
    repair_stats = None
    if repair:
        repair_stats = dvr.repair_all(
            cache_dir=cache_dir, target_date=target, recent_rows=recent_rows,
            tdx_home=tdx_home, quote_bus_path=quote_bus_path or dvr.QUOTE_BUS)
    audit = dvr.audit_today_rows(
        target, cache_dir=cache_dir, quote_bus_path=quote_bus_path or dvr.QUOTE_BUS)
    try:
        missing = dvr.active_missing_from_cache(cache_dir=cache_dir, tdx_home=tdx_home)
    except Exception:
        missing = []
    wl_missing = _watchlist_missing(
        cache_dir,
        watchlist_path if watchlist_path is not None
        else (_BASE / "stock_hunter" / "watchlist_concept.json" if cache_dir is None else None))
    try:
        prev = _prev_quality(target, state_dir=state_dir)
        prev_missing = set((prev.get("coverage") or {}).get("active_missing_all") or [])
    except Exception:
        prev_missing = set()
    new_missing = sorted(set(missing) - prev_missing) if prev_missing else []
    scans = _scan_summary(target, state_dir=scan_state_dir)

    fail_issues, warn_issues = [], []
    if repair_stats:
        if int(repair_stats.get("write_err") or 0) > 0:
            fail_issues.append({"code": "volume_repair_write_err",
                                "n": int(repair_stats.get("write_err") or 0)})
    skipped_no_data = False
    if audit.get("today_rows_n", 0) <= 0:
        # 有当日新鲜报价 ⇒ 交易日却缺今日行，判失败；无报价 ⇒ 非交易日/未开盘，跳过不误报
        if int(audit.get("quote_fresh_n") or 0) > 0:
            fail_issues.append({"code": "today_rows_missing", "date": target})
        else:
            skipped_no_data = True
    if audit.get("unit_bad_n", 0) > 0:
        fail_issues.append({"code": "unit_bad", "n": audit["unit_bad_n"],
                            "samples": audit.get("unit_bad_samples", [])[:5]})
    if audit.get("quote_mismatch_n", 0) > 0:
        fail_issues.append({"code": "quote_mismatch", "n": audit["quote_mismatch_n"],
                            "samples": audit.get("quote_mismatch_samples", [])[:5]})
    # bad_volume_n 可能是正常停牌/一字板（volume=0），仅保留在 today_audit 信息中，不判失败。
    if wl_missing:
        warn_issues.append({"code": "watchlist_missing_cache", "n": len(wl_missing),
                            "samples": wl_missing[:20]})
    if new_missing:
        warn_issues.append({"code": "new_active_missing", "n": len(new_missing),
                            "samples": new_missing[:20]})
    if mode != "prescan" and repair_stats and int(repair_stats.get("changed_rows") or 0) > 0:
        warn_issues.append({"code": "repaired_rows_after_scan",
                            "n": int(repair_stats.get("changed_rows") or 0),
                            "note": "盘后修复可能晚于当日 15:15 首扫，仅影响次日数据"})
    if fail_issues:
        status = "fail"
    elif skipped_no_data:
        status = "skipped"
    elif warn_issues:
        status = "warn"
    else:
        status = "ok"
    result = {
        "date": target,
        "mode": mode,
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": status,
        "issues": fail_issues + warn_issues,
        "fail_issues": fail_issues,
        "warn_issues": warn_issues,
        "volume_repair": repair_stats,
        "today_audit": audit,
        "coverage": {"active_missing_n": len(missing),
                     "active_missing_all": missing,
                     "active_missing_sample": missing[:30],
                     "watchlist_missing_n": len(wl_missing),
                     "watchlist_missing_sample": wl_missing[:20],
                     "new_active_missing": new_missing},
        "scans": scans,
    }
    try:
        fp = state_fp(target, state_dir=state_dir)
        old = _read_json(fp) if fp.exists() else {}
        old.update({"date": target, "updated_at": result["checked_at"],
                    mode: result, "latest": result})
        write_json_atomic(str(fp), old, indent=1)
    except Exception:
        pass
    return result


def scan_data_quality_gate(as_of, root=None, recent_rows=EOD_PRESCAN_ROWS,
                           cache_dir=None, quote_bus_path=None, tdx_home=None):
    """策略进程扫描前的只读数据质量门禁（嵌入式替代手工 `fix_daily_volume_units.py --dry`）。

    只读 dry-run：最近 `recent_rows` 行成交量单位核对（通达信尾部/quote_bus/amount）
    + 今日行审计；不写缓存、不改状态。
    返回 `{ok, reason, issues, repair:{...}, audit:{...}}`。
    `cache_dir` 不存在时（测试沙箱/无缓存环境）返回 skipped ok，保持既有测试契约。
    """
    base = Path(root or _BASE)
    cdir = Path(cache_dir) if cache_dir else base / "t_io" / "cache" / "daily_kline"
    qpath = Path(quote_bus_path) if quote_bus_path else base / "t_io" / "state" / "quote_bus.json"
    target = str(as_of)[:10]
    if not cdir.is_dir():
        return {"ok": True, "skipped": "no_cache_dir", "reason": "skipped",
                "issues": [], "repair": None, "audit": None}
    from core import daily_volume_repair as dvr
    rep = dvr.repair_all(cache_dir=cdir, target_date=target, recent_rows=recent_rows,
                         dry=True, tdx_home=tdx_home, quote_bus_path=qpath)
    audit = dvr.audit_today_rows(target, cache_dir=cdir, quote_bus_path=qpath)
    issues = []
    if int(rep.get("write_err") or 0) > 0:
        issues.append({"code": "volume_repair_write_err", "n": int(rep.get("write_err") or 0)})
    if int(rep.get("changed_rows") or 0) > 0:
        issues.append({"code": "volume_unit_diff",
                       "n": int(rep.get("changed_rows") or 0),
                       "samples": (rep.get("samples") or [])[:5],
                       "by_reason": rep.get("by_reason") or {}})
    if int(audit.get("unit_bad_n") or 0) > 0:
        issues.append({"code": "unit_bad", "n": int(audit.get("unit_bad_n") or 0),
                       "samples": (audit.get("unit_bad_samples") or [])[:5]})
    if int(audit.get("quote_mismatch_n") or 0) > 0:
        issues.append({"code": "quote_mismatch", "n": int(audit.get("quote_mismatch_n") or 0),
                       "samples": (audit.get("quote_mismatch_samples") or [])[:5]})
    if int(audit.get("today_rows_n") or 0) <= 0 and int(audit.get("quote_fresh_n") or 0) > 0:
        issues.append({"code": "today_rows_missing", "date": target})
    return {
        "ok": not issues,
        "reason": (issues[0]["code"] if issues else "ok"),
        "issues": issues,
        "repair": {k: rep.get(k) for k in ("files", "changed_files", "changed_rows",
                                           "by_reason", "recent_rows", "write_err")},
        "audit": {k: audit.get(k) for k in ("today_rows_n", "unit_bad_n", "quote_mismatch_n",
                                            "amount_missing_n", "bad_volume_n", "quote_fresh_n")},
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def load_daily_quality(target_date, state_dir=None):
    return _read_json(state_fp(target_date, state_dir=state_dir))


__all__ = ["run_daily_quality", "load_daily_quality", "state_fp",
           "scan_data_quality_gate", "EOD_PRESCAN_ROWS", "EOD_POST_TDX_ROWS"]
