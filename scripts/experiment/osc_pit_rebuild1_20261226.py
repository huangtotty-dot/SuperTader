# -*- coding: utf-8 -*-
"""OSC-PIT-REBUILD-1 研究重放运行入口（2026-12-26）。

只读生产输入 + 只写 `t_io/validation/osc_pit_rebuild1/<run_id>/`；不改生产代码/配置/账本，
不创建 KILL_SWITCH，不重启进程，不执行任何委托，不做 Git 提交。

用法：
  python scripts/experiment/osc_pit_rebuild1_20261226.py --run-id run_A
  python scripts/experiment/osc_pit_rebuild1_20261226.py --run-id run_B
  python scripts/experiment/osc_pit_rebuild1_20261226.py --compare-runs run_A run_B
  python scripts/experiment/osc_pit_rebuild1_20261226.py --tests-to-runs run_A,run_B
  python scripts/experiment/osc_pit_rebuild1_20261226.py --synthetic-smoke
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_pit_rebuild1 as R  # noqa: E402

OUT_ROOT = ROOT / "t_io" / "validation" / "osc_pit_rebuild1"
DAILY_DIR = ROOT / "t_io" / "cache" / "daily_kline"
MINS_DIR = ROOT / "t_io" / "cache" / "tushare_mins"
INDEX_FP = DAILY_DIR / "index_sh000001.json"
COMP_FP = ROOT / "t_io" / "index_regime" / "composite_temp.json"
BOOK_DIR = ROOT / "t_io" / "state" / "weak_strong_book"
METRICS_DIR = ROOT / "t_io" / "metrics"
E1_TRADES = ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1" / "e1_trades.csv"
ATTR_DIR = ROOT / "t_io" / "validation" / "osc_live_attribution_1"
REAL_DIR = ROOT / "t_io" / "validation" / "osc_realistic_expectancy_1"
AGENT_TMP = ROOT / ".agent_tmp"

ORIGINAL_REPORT = ROOT / "doc" / "research" / "2026-12-25_OSC真实口径期望重算_结论与处置建议.md"
ORIGINAL_SCRIPTS = [
    ROOT / "scripts" / "experiment" / "osc_sent_down_shallow_e1_20261223.py",
    ROOT / "scripts" / "experiment" / "osc_realistic_expectancy_20261225.py",
    ROOT / "scripts" / "experiment" / "osc_live_attribution_20261225.py",
]
ACCEPTANCE_REF_FILES = [
    AGENT_TMP / "osc_pit_rebuild1_acceptance_checks.py",
    AGENT_TMP / "osc_pit_rebuild1_acceptance_checks.json",
]
FIX2_ACCEPTANCE_REF_FILES = [
    AGENT_TMP / "osc_pit_fix2_acceptance_checks.py",
    AGENT_TMP / "osc_pit_fix2_acceptance_checks.json",
]
PARENT_REVISION = "run_20261226_fix01_a"
KIMI_FILES = [
    AGENT_TMP / "osc_expectancy_independent_review.py",
    AGENT_TMP / "osc_expectancy_independent_review.json",
    AGENT_TMP / "osc_pit_proxy_replay.py",
    AGENT_TMP / "osc_pit_proxy_replay.json",
    AGENT_TMP / "osc_pit_proxy_lookahead_e1_replay.csv",
    AGENT_TMP / "osc_pit_proxy_pit_gapheld_fresh_without_vwap.csv",
    AGENT_TMP / "osc_pit_proxy_pit_gapheld_without_vwap.csv",
    AGENT_TMP / "osc_pit_proxy_pit_loose_without_vwap.csv",
]
ORIGINAL_OUTPUTS = [
    E1_TRADES,
    ROOT / "t_io" / "validation" / "osc_sent_down_shallow_1" / "e1_summary.json",
    REAL_DIR / "summary.json",
    REAL_DIR / "trades.csv",
    ATTR_DIR / "summary.json",
    ATTR_DIR / "closed_attribution.csv",
    COMP_FP,
    INDEX_FP,
    BOOK_DIR / "positions.json",
    ROOT / "stock_hunter" / "watchlist_concept.json",
    ROOT / "t_io" / "rotation" / "industry_map.csv",
]
PROD_CODE_FILES = [
    ROOT / "core" / "cost_model.py",
    ROOT / "execution" / "auto" / "oversold_gap_confirm" / "decision.py",
    ROOT / "execution" / "auto" / "oversold_gap_confirm" / "executor.py",
    ROOT / "execution" / "auto" / "oversold_gap_confirm" / "prescreen.py",
    ROOT / "execution" / "auto" / "oversold_gap_confirm" / "hooks.py",
    ROOT / "core" / "osc_pit_rebuild1.py",
    ROOT / "scripts" / "experiment" / "osc_pit_rebuild1_20261226.py",
]


_FROZEN_MAP = {}          # frozen actual path -> original source path
_FROZEN_REVERSE = {}      # original source path -> frozen actual path
_FROZEN_ROOT = None


def _frozen_manifest_path(fz) -> Path:
    """FIX2/F5.1：冻结目录的唯一清单入口（新名优先、旧名兜底；都没有则明确失败）。"""
    fz = Path(fz)
    for name in ("frozen_input_manifest.json", "freeze_manifest.json"):
        fp = fz / name
        if fp.exists():
            return fp
    raise FileNotFoundError("frozen input manifest missing in %s" % fz)


def _apply_frozen_globals(fz):
    """把 runner 的数据路径常量切到冻结输入快照（保证双进程 Manifest 输入逐字节一致）。"""
    global DAILY_DIR, MINS_DIR, BOOK_DIR, INDEX_FP, COMP_FP, ATTR_DIR, REAL_DIR, E1_TRADES, METRICS_DIR
    global _FROZEN_MAP, _FROZEN_REVERSE, _FROZEN_ROOT
    fz = Path(fz).resolve()
    man_fp = _frozen_manifest_path(fz)
    fm = _read_json(man_fp)
    root_resolved = ROOT.resolve()
    _FROZEN_MAP, _FROZEN_REVERSE = {}, {}
    for r in fm.get("files") or []:
        raw = r.get("workspace_path") or r.get("frozen_path")
        fp_p = Path(raw).resolve()
        try:
            fp_p.relative_to(root_resolved)
        except ValueError:
            raise ValueError("FIX1/F4: frozen input path must be inside workspace: %s" % fp_p)
        fp = str(fp_p)
        sp = str(Path(r["source_path"]).resolve())
        _FROZEN_MAP[fp] = sp
        _FROZEN_REVERSE[sp] = fp
    _FROZEN_ROOT = fz
    DAILY_DIR = fz / "daily_kline"
    MINS_DIR = fz / "tushare_mins"
    BOOK_DIR = fz / "weak_strong_book"
    INDEX_FP = DAILY_DIR / "index_sh000001.json"
    COMP_FP = fz / "composite_temp.json"
    ATTR_DIR = fz / "attribution"
    REAL_DIR = fz / "realistic"
    E1_TRADES = fz / "e1_trades.csv"
    METRICS_DIR = fz / "metrics"
    _dec, _exec, prescreen = R.production_modules()
    prescreen._WL_FP = str(fz / "static" / "watchlist_concept.json")
    prescreen._INDUSTRY_MAP_FP = str(fz / "static" / "industry_map.csv")
    prescreen._CAL_FP = str(INDEX_FP)


def _actual_for(orig):
    if _FROZEN_REVERSE:
        return Path(_FROZEN_REVERSE.get(str(Path(orig).resolve()), str(orig)))
    return Path(orig)


def cmd_migrate_frozen_input(src_dir, out_root=None, repo_root=None):
    """FIX1/F4：把旧 Temp 冻结副本迁入工作区 frozen_inputs/<content-digest-id>/ 并逐文件校验。"""
    _out_root = Path(out_root).resolve() if out_root is not None else OUT_ROOT
    _repo_root = Path(repo_root).resolve() if repo_root is not None else ROOT.resolve()
    src = Path(src_dir).resolve()
    src_man_fp = src / "freeze_manifest.json"
    if not src_man_fp.exists():
        raise FileNotFoundError("source freeze manifest missing: %s" % src_man_fp)
    src_man = _read_json(src_man_fp)
    recs = []
    for r in src_man.get("files") or []:
        rel = str(r["rel"])
        fp = Path(r["frozen_path"])
        recs.append({"rel": rel, "temp_path": str(fp), "source_path": str(r.get("source_path") or ""),
                     "size": int(r["size"]), "sha256": str(r["sha256"])})
    recs.sort(key=lambda x: x["rel"])
    content_digest = hashlib.sha256(
        json.dumps([[r["rel"], r["size"], r["sha256"]] for r in recs],
                   ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    fid = "fi-" + content_digest[:16]
    dest = (_out_root / "frozen_inputs" / fid).resolve()
    try:
        dest.relative_to(_repo_root)
    except ValueError:
        raise ValueError("frozen dest must be inside workspace")
    if dest.exists() and any(dest.iterdir()):
        # 已存在则必须内容一致，不覆盖不同内容
        old_man = dest / "frozen_input_manifest.json"
        if not old_man.exists():
            raise RuntimeError("dest exists without manifest: %s" % dest)
        old = _read_json(old_man)
        if old.get("content_digest") != content_digest:
            raise RuntimeError("FROZEN_REVISION_CONFLICT: %s" % dest)
        print(json.dumps({"frozen_input_id": fid, "content_digest": content_digest,
                          "workspace_root": str(dest), "already_present": True,
                          "file_count": old.get("file_count"), "total_bytes": old.get("total_bytes")},
                         ensure_ascii=False, indent=2))
        return
    dest.mkdir(parents=True, exist_ok=True)
    out_files = []
    bad = []
    total = 0
    for i, r in enumerate(recs):
        sp = Path(r["temp_path"])
        dp = dest / r["rel"]
        dp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sp, dp)
        h = R.sha256_file(dp)
        size = dp.stat().st_size
        if h != r["sha256"] or size != r["size"]:
            bad.append({"rel": r["rel"], "expected_sha256": r["sha256"], "got_sha256": h,
                        "expected_size": r["size"], "got_size": size})
        total += size
        out_files.append({
            "rel": r["rel"], "workspace_path": str(dp.resolve()), "temp_path": r["temp_path"],
            "source_path": r["source_path"], "size": size, "sha256": h,
        })
    if bad:
        raise RuntimeError("migrated file hash mismatch: %d files, sample=%s" % (len(bad), bad[:3]))
    manifest = {
        "research_id": "OSC-PIT-REBUILD-1-FIX1",
        "frozen_input_id": fid,
        "content_digest": content_digest,
        "content_digest_definition": "sha256(canonical_json(sorted [[rel,size,sha256]]))",
        "source_temp_root": str(src),
        "workspace_root": str(dest),
        "migrated_from_manifest_sha256": R.sha256_file(src_man_fp),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "file_count": len(out_files),
        "total_bytes": total,
        "note": ("冻结输入从工作区外 Temp 迁移至工作区内并逐文件核对 rel/size/sha256；"
                 "A/B 两个新 run 共享此目录（只读输入）；旧 Temp 路径仅作来源记录。"),
        "files": out_files,
    }
    R._write_json(dest / "frozen_input_manifest.json", manifest)
    print(json.dumps({"frozen_input_id": fid, "content_digest": content_digest,
                      "workspace_root": str(dest), "file_count": len(out_files),
                      "total_bytes": total, "mismatch_count": len(bad),
                      "elapsed_sec": None}, ensure_ascii=False, indent=2))


def cmd_freeze(frozen_dir):
    """把本次研究实际读取的易变输入（日线/分钟/快照/情绪/账本/参考）冻结到独立目录。"""
    global DAILY_DIR, MINS_DIR, BOOK_DIR, INDEX_FP, COMP_FP, ATTR_DIR, REAL_DIR, E1_TRADES, METRICS_DIR
    fz = Path(frozen_dir).resolve()
    try:
        fz.relative_to(ROOT.resolve())
    except ValueError:
        raise ValueError("FIX1/F4: freeze output must be inside workspace: %s" % fz)
    if fz.exists() and any(fz.iterdir()):
        raise RuntimeError("frozen dir must be new or empty: %s" % fz)
    t0 = time.time()
    meta, boards = _load_universe()
    calendar = _load_calendar()
    daily, daily_files = _load_daily(list(boards))
    cfg = {**R.DEFAULT_CONFIG}
    snapshots, snapshot_meta, snap_files = _load_snapshots(cfg["start_date"], cfg["end_date"])
    try:
        positions = _read_json(BOOK_DIR / "positions.json")
    except Exception:
        positions = {"open": {}, "closed": {}}
    codes = _required_codes({"calendar": calendar, "daily": daily, "boards": boards,
                             "snapshots": snapshots, "positions": positions}, cfg)
    eq_files = sorted(METRICS_DIR.glob("equity_daily_*.json"))
    plan = []  # (source_path, rel_dest)
    for fp in daily_files:
        plan.append((fp, "daily_kline/" + fp.name))
    plan.append((INDEX_FP, "daily_kline/index_sh000001.json"))
    for code in sorted(codes):
        suffix = ".SH" if code[:1] in "69" else ".SZ"
        for pat in ("_30min.json", "_5min.json"):
            fp = MINS_DIR / f"{code}{suffix}{pat}"
            if fp.exists():
                plan.append((fp, "tushare_mins/" + fp.name))
    for fp in snap_files:
        plan.append((fp, "weak_strong_book/" + fp.name))
    plan.append((BOOK_DIR / "positions.json", "weak_strong_book/positions.json"))
    plan.append((COMP_FP, "composite_temp.json"))
    for p in (ATTR_DIR / "summary.json", ATTR_DIR / "closed_attribution.csv"):
        if p.exists():
            plan.append((p, "attribution/" + p.name))
    for fp in eq_files:
        plan.append((fp, "metrics/" + fp.name))
    plan.append((E1_TRADES, "e1_trades.csv"))
    for p in (REAL_DIR / "summary.json", REAL_DIR / "trades.csv"):
        if p.exists():
            plan.append((p, "realistic/" + p.name))
    plan.append((ROOT / "stock_hunter" / "watchlist_concept.json",
                 "static/watchlist_concept.json"))
    plan.append((ROOT / "t_io" / "rotation" / "industry_map.csv",
                 "static/industry_map.csv"))
    files = []
    seen = set()
    for src, rel in plan:
        src = Path(src)
        if not src.exists():
            continue
        key = str(src.resolve())
        if key in seen:
            continue
        seen.add(key)
        dst = fz / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        rec = R.file_meta(dst, "frozen_copy")
        st_src = src.stat()
        files.append({
            "rel": rel, "frozen_path": str(dst.resolve()),
            "source_path": str(src.resolve()), "size": int(st_src.st_size),
            "sha256": rec["sha256"],
            "source_mtime_iso": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(st_src.st_mtime)),
        })
    manifest = {
        "research_id": "OSC-PIT-REBUILD-1",
        "freeze_note": ("易变输入冻结快照：用于消除并行外部进程（GUI/main/其他研究）写 "
                        "tushare_mins/daily_kline 对双进程确定性 Manifest 的干扰；"
                        "source_inventory 记录原始 source_path 与冻结副本 sha256。"),
        "frozen_root": str(fz),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "file_count": len(files),
        "total_bytes": sum(r["size"] for r in files),
        "required_minute_codes": len(codes),
        "files": files,
    }
    R._write_json(fz / "freeze_manifest.json", manifest)
    print(json.dumps({
        "frozen_root": str(fz), "file_count": len(files),
        "total_bytes": manifest["total_bytes"], "required_minute_codes": len(codes),
        "elapsed_sec": round(time.time() - t0, 1),
    }, ensure_ascii=False, indent=2))


def _read_json(fp):
    with Path(fp).open(encoding="utf-8") as f:
        return json.load(f)


def _load_calendar():
    x = _read_json(INDEX_FP)
    return sorted({str(r["date"]) for r in (x.get("rows") or []) if r.get("date")})


def _load_universe():
    _dec, _exec, prescreen = R.production_modules()
    meta = prescreen.full_market_meta()
    bmap = prescreen.universe_board_map(full_market=True)
    return meta, bmap


def _load_daily(codes):
    """只保留 >= 2025-10-01 的行（MA20 预热 + 2026 全窗口）。"""
    daily = {}
    files = []
    for code in codes:
        fp = DAILY_DIR / f"{code}.json"
        if not fp.exists():
            continue
        try:
            with fp.open(encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            continue
        rows = []
        for r in raw.get("rows") or []:
            d = r.get("date")
            if not d or str(d) < "2025-10-01":
                continue
            try:
                rows.append((str(d), float(r["open"]), float(r["high"]), float(r["low"]),
                             float(r["close"]), float(r.get("volume") or 0.0)))
            except (KeyError, TypeError, ValueError):
                continue
        if rows:
            rows.sort(key=lambda x: x[0])
            daily[str(code)] = rows
            files.append(fp)
    return daily, files


def _load_snapshots(start, end):
    snapshots, snapshot_meta, files = {}, {}, []
    for fp in sorted(BOOK_DIR.glob("decision_*.json")):
        m = re.match(r"decision_(\d{4}-\d{2}-\d{2})\.json$", fp.name)
        if not m:
            continue
        d = m.group(1)
        if not (start <= d <= end):
            continue
        try:
            x = _read_json(fp)
        except Exception:
            continue
        if str(x.get("date")) != d:
            continue
        pool = {}
        for s in x.get("stocks") or []:
            code = str(s.get("code") or "").zfill(6)
            if not code.isdigit():
                continue
            pool[code] = {
                "prev_close": s.get("prev_close"), "ma20": s.get("ma20"),
                "board": s.get("board") or "",
                "low": s.get("low"), "close": s.get("close"), "vwap": s.get("vwap"),
                "open_gap": s.get("open_gap"), "gap": s.get("gap"),
                "name": s.get("name") or "",
                "status": s.get("status") or "", "reason": s.get("reason") or "",
                "rank": s.get("rank"),
            }
        snapshots[d] = pool
        src_path = _FROZEN_MAP.get(str(fp.resolve()), str(fp))
        snapshot_meta[d] = {
            "picks": [str(p.get("code")) for p in (x.get("picks") or [])],
            "picks_full": [dict(p) for p in (x.get("picks") or []) if isinstance(p, dict)],
            "funnel": x.get("funnel"),
            "mode": x.get("mode"),
            "generated_at": x.get("generated_at"),
            "source_file": src_path,
            "source_sha256": R.sha256_file(fp),
        }
        files.append(fp)
    return snapshots, snapshot_meta, files


def _load_minutes(codes):
    """读取 30min/5min 缓存（只读）。"""
    m30, m5, files = {}, {}, []
    for code in sorted(codes):
        suffix = ".SH" if code[:1] in "69" else ".SZ"
        for pat, target in (("_30min.json", m30), ("_5min.json", m5)):
            fp = MINS_DIR / f"{code}{suffix}{pat}"
            if not fp.exists():
                continue
            try:
                with fp.open(encoding="utf-8") as f:
                    payload = json.load(f)
            except Exception:
                continue
            parsed = R.parse_minute_rows(payload.get("rows") or [])
            if parsed:
                target[code] = parsed
                files.append(fp)
    return m30, m5, files


def _required_codes(bundle, cfg):
    """先算候选池并集（只用日线/快照，不读分钟）。"""
    daily_prep = R.prepare_daily(bundle["daily"])
    calendar = bundle["calendar"]
    boards = bundle["boards"]
    codes = set()
    for code, rec in (bundle.get("positions") or {}).get("open", {}).items():
        codes.add(str(code))
    for d in calendar:
        if not (cfg["start_date"] <= d <= cfg["end_date"]):
            continue
        snap = bundle["snapshots"].get(d)
        if snap:
            codes.update(snap.keys())
        else:
            pool, _st = R.build_pit_pool(d, calendar, daily_prep, boards,
                                         board_top_n=cfg["board_top_n"],
                                         lu_threshold=cfg["lu_threshold"])
            codes.update(pool.keys())
    return codes


def _reference_numbers():
    out = {}
    ind_fp = AGENT_TMP / "osc_expectancy_independent_review.json"
    pit_fp = AGENT_TMP / "osc_pit_proxy_replay.json"
    try:
        ind = _read_json(ind_fp)
        d = ind.get("independent_variants", {}).get("D_ind", {})
        ci = ind.get("D_confidence_intervals", {})
        out.update({
            "old_report_n": 437,
            "independent_n": d.get("n"),
            "independent_sample": ind.get("sample"),
            "independent_mean_pct": d.get("mean"),
            "independent_median_pct": d.get("median"),
            "independent_win_rate_pct": d.get("win_rate"),
            "independent_std_pct": d.get("std"),
            "independent_trade_cluster_ci95": (ci.get("trade_cluster") or {}).get("ci95"),
            "independent_daily_cluster_ci95": (ci.get("daily_cluster") or {}).get("ci95"),
            "independent_circular_block_ci95": (ci.get("circular_block") or {}).get("ci95"),
            "independent_cost_sensitivity": ind.get("D_cost_sensitivity"),
            "independent_periods": ind.get("D_periods"),
            "gate_audit_444": ind.get("production_gate_audit_of_report_sample"),
            "independent_review_path": str(ind_fp),
        })
    except Exception as e:
        out["independent_review_error"] = "%s: %s" % (type(e).__name__, e)
    try:
        pit = _read_json(pit_fp)
        arm = (pit.get("arms") or {}).get("pit_gapheld_without_vwap") or {}
        arm_fresh = (pit.get("arms") or {}).get("pit_gapheld_fresh_without_vwap") or {}
        out.update({
            "pit_proxy_mean": (arm.get("resolved_closed_only") or {}).get("mean"),
            "pit_proxy_selected": arm.get("selected_signals"),
            "pit_proxy_resolved": arm.get("resolved"),
            "pit_proxy_ci95": arm.get("trade_cluster_ci95"),
            "pit_proxy_fresh_mean": (arm_fresh.get("resolved_closed_only") or {}).get("mean"),
            "pit_proxy_fresh_selected": arm_fresh.get("selected_signals"),
            "pit_proxy_path": str(pit_fp),
        })
    except Exception as e:
        out["pit_proxy_error"] = "%s: %s" % (type(e).__name__, e)
    return out


def _legacy_reconciliation(reference):
    e1_rows = 0
    try:
        with E1_TRADES.open(encoding="utf-8-sig", newline="") as f:
            for _ in csv.DictReader(f):
                e1_rows += 1
    except Exception:
        pass
    real_rows = 0
    d_non_null = 0
    d_null = 0
    try:
        with (REAL_DIR / "trades.csv").open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                real_rows += 1
                if r.get("D_tcombo_pop05") not in (None, ""):
                    d_non_null += 1
                else:
                    d_null += 1
    except Exception:
        pass
    ga = reference.get("gate_audit_444") or {}
    try:
        real_sum = _read_json(REAL_DIR / "summary.json")
        real_skipped = real_sum.get("sample", {}).get("skipped", {})
    except Exception:
        real_skipped = {}
    ind_sample = reference.get("independent_sample") or {}
    ind_skipped = ind_sample.get("skipped") or {}
    return {
        "old_report_n_D": 437,
        "independent_n_D": reference.get("independent_n"),
        "e1_trades_csv_rows": e1_rows,
        "realistic_expectancy_trades_rows": real_rows,
        "realistic_sample_skipped": real_skipped,
        "realistic_D_tcombo_pop05_non_null_n": d_non_null,
        "realistic_D_tcombo_pop05_null_open_end_n": d_null,
        "independent_sample_skipped": ind_skipped,
        "independent_entry_checks": ind_sample.get("entry_checks"),
        "independent_gate_audit_444": ga,
        "rows_gap_not_held_at_1000_low_lt_prev_close": ga.get("gap_not_held_at_1000"),
        "rows_open_gap_gt_8pct": ga.get("open_gap_gt_8pct"),
        "rows_entry_amount_unavailable": ga.get("entry_amount_unavailable"),
        "explanation": (
            "旧 437 = osc_realistic_expectancy_1 从 e1_trades.csv 444 行中跳过 7 行 "
            "missing_entry_bar 后的样本（sample.n_signals=437，D 臂 437 全部闭合）；"
            "独立复算 436 = 更严格逐棒复算：要求精确 10:00 棒，跳过 8 行 missing_exact_entry_1000"
            "（其中 1 行入场棒与 E1 不一致；realistic 脚本对缺 10:00 棒曾回退到首棒）。"
            "旧 E1 样本另有两处缺陷：D 日收盘前视、未来闭合状态影响 top4，且不要求缺口守住与 VWAP。"
            "新 PIT 管线使用生产 decision.evaluate（low>=prev_close 缺口守住、close>prev_close、"
            "close>VWAP）、G8 开盘 gap 上限（旧 E1 错用 gap10 上限）、MIN_POOL=3、as-of 昨收新鲜度、"
            "复权/公司行动校验与交易日历退出，且归档快照日期直接采用生产 10:00 决策 picks；"
            "缺 VWAP/1min 显式 proxy_replay。因此新样本 n 与旧 437/436 不同是方法差异而非硬编码。"),
    }


def build_real_bundle(cfg):
    t0 = time.time()
    if cfg.get("frozen_input"):
        _apply_frozen_globals(cfg["frozen_input"])
    input_records = []
    meta, boards = _load_universe()
    meta_simple = {c: {"name": (v or {}).get("name", "")} for c, v in meta.items()}
    calendar = _load_calendar()
    daily, daily_files = _load_daily(list(boards))
    snapshots, snapshot_meta, snap_files = _load_snapshots(cfg["start_date"], cfg["end_date"])
    comp_raw = _read_json(COMP_FP)
    sent_ma = {}
    for d, v in comp_raw.items():
        if isinstance(v, dict) and v.get("sent_ma") is not None:
            try:
                sent_ma[str(d)] = float(v["sent_ma"])
            except (TypeError, ValueError):
                pass
    # universe / watchlist / board map 血缘（FIX1/F6.2）
    wl_orig = ROOT / "stock_hunter" / "watchlist_concept.json"
    im_orig = ROOT / "t_io" / "rotation" / "industry_map.csv"
    wl_actual = _actual_for(wl_orig)
    im_actual = _actual_for(im_orig)
    wl_sha = R.sha256_file(wl_actual) if wl_actual.exists() else ""
    im_sha = R.sha256_file(im_actual) if im_actual.exists() else ""
    universe_meta = {
        "watchlist": {"path": str(wl_orig), "sha256": wl_sha, "visible_time": "NA",
                      "na_reason": "no_historical_as_of_watchlist_snapshot"},
        "board_map": {"path": str(im_orig), "sha256": im_sha, "visible_time": "NA",
                      "na_reason": "no_historical_as_of_board_map_snapshot"},
        "universe_source_path": "%s | %s (current_full_market_meta + universe_board_map)" % (
            wl_orig, im_orig),
        "universe_sha256": hashlib.sha256(("%s:%s" % (wl_sha, im_sha)).encode("utf-8")).hexdigest(),
    }
    freeze_info = {}
    if _FROZEN_ROOT is not None:
        try:
            _fman = _frozen_manifest_path(_FROZEN_ROOT)
            fm = _read_json(_fman)
            _msha = R.sha256_file(_fman)
            if not R.is_valid_sha256_hex(_msha):
                raise ValueError("invalid manifest sha256: %r" % (_msha,))
            freeze_info = {
                "frozen_input_id": fm.get("frozen_input_id"),
                "content_digest": fm.get("content_digest"),
                "workspace_root": fm.get("workspace_root"),
                "source_temp_root": fm.get("source_temp_root"),
                "file_count": fm.get("file_count"),
                "total_bytes": fm.get("total_bytes"),
                "manifest_path": str(_fman),
                "manifest_sha256": _msha,
            }
        except Exception as e:
            # 失败关闭：不留空哈希静默通过；由 core resolve_input_manifest_sha256 判 BLOCKED_DATA
            freeze_info = {"workspace_root": str(_FROZEN_ROOT), "manifest_sha256": None,
                           "error": "%s: %s" % (type(e).__name__, e)}
    bundle = {
        "root": str(ROOT),
        "calendar": calendar,
        "daily": daily,
        "boards": boards,
        "meta": meta_simple,
        "universe_meta": universe_meta,
        "freeze_info": freeze_info,
        "mins30": {},
        "mins5": {},
        "snapshots": snapshots,
        "snapshot_meta": snapshot_meta,
        "sent_ma": sent_ma,
        "input_records": input_records,
        "code_files": [],
        "git_identity": R.git_identity(ROOT),
        "protected_files": [],
        "reference": _reference_numbers(),
    }
    codes = _required_codes(bundle, cfg)
    m30, m5, min_files = _load_minutes(codes)
    bundle["mins30"] = m30
    bundle["mins5"] = m5
    load_sec = round(time.time() - t0, 1)

    # ledger / equity / attribution
    try:
        bundle["positions"] = _read_json(BOOK_DIR / "positions.json")
    except Exception:
        bundle["positions"] = {"open": {}, "closed": {}}
    try:
        bundle["attribution_summary"] = _read_json(ATTR_DIR / "summary.json")
    except Exception:
        bundle["attribution_summary"] = {}
    eq_files = sorted(METRICS_DIR.glob("equity_daily_*.json"))
    if eq_files:
        try:
            bundle["equity_daily_first"] = _read_json(eq_files[0])
            bundle["equity_daily_latest"] = _read_json(eq_files[-1])
        except Exception:
            pass
    bundle["legacy_sample_reconciliation"] = _legacy_reconciliation(bundle["reference"])

    # ── 输入 provenance 记录 ──
    seen = set()

    def add_rec(path, role, event_date=None, visible_time=None):
        p = Path(path)
        key = (str(p.resolve()), role)
        if key in seen:
            return
        seen.add(key)
        rec = R.file_meta(p, role, event_date, visible_time)
        src = _FROZEN_MAP.get(key)
        if src:
            rec["source_path"] = src
            rec["frozen_path"] = key
            rec["path"] = src
        input_records.append(rec)

    add_rec(ORIGINAL_REPORT, "original_report")
    for p in ORIGINAL_SCRIPTS:
        add_rec(p, "original_experiment_script")
    for p in KIMI_FILES:
        add_rec(p, "kimi_reference_readonly")
    for p in ACCEPTANCE_REF_FILES:
        add_rec(p, "kimi_acceptance_reference_readonly")
    add_rec(_actual_for(ROOT / "stock_hunter" / "watchlist_concept.json"),
            "universe_watchlist_source", visible_time="NA:no_historical_as_of_watchlist_snapshot")
    add_rec(_actual_for(ROOT / "t_io" / "rotation" / "industry_map.csv"),
            "universe_board_map_source", visible_time="NA:no_historical_as_of_board_map_snapshot")
    for p in ORIGINAL_OUTPUTS:
        add_rec(_actual_for(p), "original_output_or_frozen_input")
    add_rec(COMP_FP, "sentiment_composite_temp", visible_time="T-1 close (as-of D 10:00)")
    add_rec(INDEX_FP, "trading_calendar_source")
    add_rec(E1_TRADES, "legacy_e1_trades_frozen")
    add_rec(BOOK_DIR / "positions.json", "production_ledger_readonly")
    for fp in eq_files:
        if fp.name in (eq_files[0].name, eq_files[-1].name):
            add_rec(fp, "equity_daily_snapshot_readonly")
    if _FROZEN_ROOT is not None:
        bundle["freeze_root"] = str(_FROZEN_ROOT)
        # FIX2/F5.1：与 freeze_info 同源同值（唯一来源是实际 frozen_input_manifest.json）
        bundle["freeze_manifest_sha256"] = freeze_info.get("manifest_sha256")
        if freeze_info.get("manifest_path"):
            bundle["freeze_manifest_path"] = freeze_info["manifest_path"]
        if freeze_info.get("error"):
            bundle["freeze_manifest_error"] = freeze_info["error"]
    for fp in snap_files:
        add_rec(fp, "production_decision_snapshot",
                event_date=re.search(r"(\d{4}-\d{2}-\d{2})", fp.name).group(1),
                visible_time="10:00 decision snapshot")
    for fp in daily_files:
        add_rec(fp, "daily_kline_cache")
    for fp in min_files:
        add_rec(fp, "minute_cache_30min_or_5min")
    for p in PROD_CODE_FILES:
        add_rec(p, "production_or_research_code")
    bundle["source_file_counts"] = {
        "daily_kline_files": len(daily_files), "minute_files": len(min_files),
        "snapshot_files": len(snap_files), "required_minute_codes": len(codes),
        "load_seconds": load_sec,
        "frozen_input": (str(_FROZEN_ROOT) if _FROZEN_ROOT is not None else None),
        "freeze_manifest_sha256": bundle.get("freeze_manifest_sha256"),
    }
    bundle["code_files"] = [R.file_meta(p, "critical_code") for p in PROD_CODE_FILES]
    all_inputs_hashed = bool(input_records) and all(r.get("sha256") for r in input_records)
    all_code_hashed = bool(bundle["code_files"]) and all(c.get("sha256") for c in bundle["code_files"])
    frozen_ok = True
    if _FROZEN_ROOT is not None:
        frozen_ok = bool(freeze_info.get("manifest_sha256") and freeze_info.get("content_digest"))
    bundle["manifest_complete"] = bool(all_inputs_hashed and all_code_hashed and frozen_ok)
    # 保护清单（原始报告/原脚本/Kimi 复核文件/原输出）
    protected = []
    for p in [ORIGINAL_REPORT] + ORIGINAL_SCRIPTS + KIMI_FILES + ORIGINAL_OUTPUTS:
        protected.append(R.file_meta(p, "protected_original"))
    bundle["protected_files"] = protected
    bundle["protected_before"] = {r["path"]: r["sha256"] for r in protected}
    return bundle


def verify_protected(bundle):
    before = bundle.get("protected_before") or {}
    changed = []
    for p, h in before.items():
        try:
            now = R.sha256_file(p)
        except OSError:
            now = None
        if now != h:
            changed.append({"path": p, "before": h, "after": now})
    return {"protected_files_checked": len(before), "protected_files_changed": changed,
            "protected_files_unchanged": len(changed) == 0}


def refresh_manifest_artifact(out_dir: Path, filename: str):
    man_fp = out_dir / "run_manifest.json"
    if not man_fp.exists():
        return
    man = _read_json(man_fp)
    fp = out_dir / filename
    if fp.exists():
        man.setdefault("artifacts", {})[filename] = {
            "size": fp.stat().st_size, "sha256": R.sha256_file(fp)}
        R._write_json(man_fp, man)


def cmd_run(run_id: str, cfg_overrides: dict):
    cfg = {**R.DEFAULT_CONFIG, **(cfg_overrides or {})}
    out_dir = OUT_ROOT / run_id
    bundle = build_real_bundle(cfg)
    bundle["parent_revision"] = PARENT_REVISION
    res = R.run_rebuild(bundle, cfg, out_dir=out_dir, run_id=run_id, write_manifest=True)
    fz_root = (bundle.get("freeze_info") or {}).get("workspace_root") or bundle.get("freeze_root")
    if fz_root:
        try:
            fm_src = _frozen_manifest_path(Path(fz_root))
        except FileNotFoundError:
            fm_src = None
        if fm_src is not None:
            shutil.copy2(fm_src, out_dir / "frozen_input_manifest.json")
            refresh_manifest_artifact(out_dir, "frozen_input_manifest.json")
    # FIX1 §2.3：只读验收复核证据复制到新 run 目录并记录来源（哈希已在 source_inventory/inputs）
    for p in list(ACCEPTANCE_REF_FILES) + list(FIX2_ACCEPTANCE_REF_FILES):
        if p.exists():
            dst = out_dir / ("reference_" + p.name)
            shutil.copy2(p, dst)
            refresh_manifest_artifact(out_dir, dst.name)
    protect = verify_protected(bundle)
    summary_fp = out_dir / "summary.json"
    summary = _read_json(summary_fp)
    summary["protected_files_check"] = protect
    summary["protected_files_unchanged"] = protect["protected_files_unchanged"]
    summary["input_loading"] = bundle.get("source_file_counts")
    R._write_json(summary_fp, summary)
    refresh_manifest_artifact(out_dir, "summary.json")
    digest_txt = out_dir / "deterministic_digest.txt"
    R._write_text(digest_txt,
                  "core_digest=%s\npreregistration_sha256=%s\nrun_id=%s\n"
                  "determinism_check=PENDING_COMPARE\n" % (
                      res["core_digest"], res["preregistration_sha256"], run_id))
    refresh_manifest_artifact(out_dir, "deterministic_digest.txt")
    print(json.dumps({
        "run_id": run_id, "out_dir": str(out_dir),
        "final_status": res["final_status"],
        "funnel": res["summary"]["funnel"],
        "core_digest": res["core_digest"],
        "preregistration_sha256": res["preregistration_sha256"],
        "protected_files_unchanged": protect["protected_files_unchanged"],
        "load_seconds": bundle.get("source_file_counts", {}).get("load_seconds"),
    }, ensure_ascii=False, indent=2))


def cmd_compare(run_a: str, run_b: str):
    da = _read_json(OUT_ROOT / run_a / "core_digest.json")
    db = _read_json(OUT_ROOT / run_b / "core_digest.json")
    a = da.get("core_digest")
    b = db.get("core_digest")
    same = a == b
    comps_a = da.get("payload_components_sha256") or {}
    comps_b = db.get("payload_components_sha256") or {}
    diff_keys = sorted(k for k in set(comps_a) | set(comps_b)
                       if comps_a.get(k) != comps_b.get(k))
    payload = {
        "run_a": run_a, "run_b": run_b,
        "core_digest_a": a, "core_digest_b": b,
        "identical": bool(same), "differing_components": diff_keys,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    for rid in (run_a, run_b):
        R._write_text(OUT_ROOT / rid / "deterministic_digest.txt",
                      "core_digest=%s\ncompare_runs=%s,%s\nidentical=%s\n"
                      "differing_components=%s\nchecked_at=%s\n" % (
                          same and a or "%s|%s" % (a, b), run_a, run_b, same,
                          ",".join(diff_keys) or "none", payload["checked_at"]))
        refresh_manifest_artifact(OUT_ROOT / rid, "deterministic_digest.txt")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not same:
        sys.exit(2)


TEST_COMMANDS = None


def _default_test_specs():
    return [
        ("new_core", [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                      "tests.phase3.test_osc_pit_rebuild1", "-v"]),
        ("new_mechanism", [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                           "tests.phase3.test_osc_pit_rebuild1_mechanism", "-v"]),
        ("new_portfolio", [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                           "tests.phase3.test_osc_pit_rebuild1_portfolio", "-v"]),
        ("existing_cost_model", [sys.executable, "-W", "error::ResourceWarning", "-m", "unittest",
                                 "tests.phase3.test_cost_model", "-v"]),
        ("existing_osc_decision_record", [sys.executable, "-W", "error::ResourceWarning", "-m",
                                          "unittest", "tests.phase3.test_osc_decision_record", "-v"]),
        ("existing_osc_days_held_calendar", [sys.executable, "-W", "error::ResourceWarning", "-m",
                                             "unittest", "tests.phase3.test_osc_days_held_calendar", "-v"]),
        ("existing_osc_pack_v2", [sys.executable, "-W", "error::ResourceWarning", "-m",
                                  "unittest", "tests.phase3.test_osc_pack_v2", "-v"]),
        ("existing_osc_prescreen_tiebreak", [sys.executable, "-W", "error::ResourceWarning", "-m",
                                             "unittest", "tests.phase3.test_osc_prescreen_tiebreak", "-v"]),
    ]


def cmd_tests_to_runs(run_ids: list):
    sections = []
    overall_ok = True
    for name, cmd in _default_test_specs():
        t0 = time.time()
        cp = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=1800)
        out = (cp.stdout or "") + (cp.stderr or "")
        m = re.search(r"Ran (\d+) tests?", out)
        ran = int(m.group(1)) if m else None
        ok = cp.returncode == 0 and ("OK" in out or "ok" in out.lower())
        if cp.returncode != 0:
            overall_ok = False
        sections.append({
            "name": name, "command": " ".join(cmd), "returncode": cp.returncode,
            "tests_ran": ran, "passed": bool(cp.returncode == 0),
            "elapsed_sec": round(time.time() - t0, 1),
            "tail": "\n".join(out.strip().splitlines()[-15:]),
        })
    for rid in run_ids:
        fp = OUT_ROOT / rid / "test_results.txt"
        lines = ["OSC-PIT-REBUILD-1 test_results.txt",
                 "workspace=%s" % ROOT,
                 "timestamp=%s" % time.strftime("%Y-%m-%d %H:%M:%S"),
                 "python=%s" % sys.version.split()[0],
                 "all_unit_tests_passed=%s" % overall_ok,
                 "note=回归（run_regression.py --fast / 全量）须在工作区静止且 GUI 退出后另跑；"
                 "其结果见对应日志/最终报告。", ""]
        for s in sections:
            lines.append("### %s" % s["name"])
            lines.append("command: %s" % s["command"])
            lines.append("returncode=%s tests_ran=%s passed=%s elapsed=%ss" % (
                s["returncode"], s["tests_ran"], s["passed"], s["elapsed_sec"]))
            lines.append(s["tail"])
            lines.append("")
        R._write_text(fp, "\n".join(lines))
        refresh_manifest_artifact(OUT_ROOT / rid, "test_results.txt")
    print(json.dumps({"ok": overall_ok, "sections": [
        {k: v for k, v in s.items() if k != "tail"} for s in sections]},
        ensure_ascii=False, indent=2))
    if not overall_ok:
        sys.exit(1)


def cmd_synthetic_smoke():
    with tempfile.TemporaryDirectory() as td:
        b = R.synthetic_bundle()
        res = R.run_rebuild(b, {"start_date": "2026-07-20", "end_date": "2026-07-31",
                                "bootstrap_iters": 300}, td)
        print(json.dumps({"final_status": res["final_status"],
                          "funnel": res["summary"]["funnel"],
                          "core_digest": res["core_digest"]},
                         ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id")
    ap.add_argument("--compare-runs", nargs=2)
    ap.add_argument("--tests-to-runs")
    ap.add_argument("--synthetic-smoke", action="store_true")
    ap.add_argument("--bootstrap-iters", type=int, default=None)
    ap.add_argument("--freeze-input")
    ap.add_argument("--migrate-frozen-input")
    ap.add_argument("--frozen-input")
    args = ap.parse_args()
    if args.migrate_frozen_input:
        cmd_migrate_frozen_input(args.migrate_frozen_input)
        return
    if args.freeze_input:
        cmd_freeze(args.freeze_input)
        return
    if args.synthetic_smoke:
        cmd_synthetic_smoke()
        return
    if args.compare_runs:
        cmd_compare(args.compare_runs[0], args.compare_runs[1])
        return
    if args.tests_to_runs:
        cmd_tests_to_runs([x.strip() for x in args.tests_to_runs.split(",") if x.strip()])
        return
    if args.run_id:
        cfg = {}
        if args.bootstrap_iters:
            cfg["bootstrap_iters"] = args.bootstrap_iters
        if args.frozen_input:
            cfg["frozen_input"] = args.frozen_input
        cmd_run(args.run_id, cfg)
        return
    ap.print_help()


if __name__ == "__main__":
    main()
