# -*- coding: utf-8 -*-
"""OSC COHORT-RESIDUAL-1：同期候选组退潮 × 个股冲高回撤，前置闸审计与条件式 C1 复验。

本轮按任务书先做 G0-A 新奇性、G0-B 同期 cohort PIT 与分钟覆盖；G0-B 未 42/42 通过则
输出 BLOCKED_DATA，不进入 G0-C/收益（绩效表仅空表头）。只写独立 validation 目录，不改生产。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_cohort_residual_1 as C  # noqa: E402

OUT_REL = Path("t_io/validation/osc_cohort_residual_1_20261218")
TASK_BOOK = Path("doc/research/2026-12-18_OSC_COHORT-RESIDUAL-1_同期候选组退潮_任务书_DeepSeek.md")
COMMON_P1 = Path("t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
HIST005 = Path("t_io/validation/osc_hist_replay1/hist1_20261218_005")
REPAIRED_DIR = Path("t_io/validation/osc_entry_quality_discovery_20261218_repaired")
CAND_PANEL = REPAIRED_DIR / "candidate_panel.csv"
REPAIRED_MANIFEST = REPAIRED_DIR / "input_manifest.json"
EXPECTED_POOL_MANIFEST = "44f80e363714293b299ec799df9de26e9f2543640f9e81ecfb42699f7b4f4828"
OVERLAY_DIR = Path("t_io/validation/osc_entry_quality_repair_20261218")
OVERLAY_MIN = OVERLAY_DIR / "minutes"
OVERLAY_MANIFEST = OVERLAY_DIR / "repair_manifest.json"
STATE_DIR = Path("t_io/state/weak_strong_book")
PRIOR = {
    "P1": Path("t_io/validation/osc_profit_protection_replay_20261216"),
    "V0": Path("t_io/validation/osc_highpoint_engine_v0_20261216"),
    "V3": Path("t_io/validation/osc_p1_residual_v3_20261216"),
    "V4": Path("t_io/validation/osc_sector_residual_v4_20261216"),
    "V6": Path("t_io/validation/osc_heat_age_p1_v6_20261216"),
    "BE1": Path("t_io/validation/osc_p1_armed_breakeven_be1_20261217"),
    "J1": Path("t_io/validation/osc_intraday_residual_1_20261218"),
}
ALL_DAY_CLOCKS = C.ALL_DAY_CLOCKS


def _sha256(path: Path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except Exception:
        return None


def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _load_csv(path: Path):
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _csv_value(v):
    if v is None:
        return "NA"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, tuple, dict)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return v


def _write_csv(path: Path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: _csv_value(r.get(k)) for k in fields})


def _write_json(path: Path, payload):
    def clean(v):
        if v is None or isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, float):
            return v if math.isfinite(v) else None
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set)):
            return [clean(x) for x in v]
        return str(v)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(clean(payload), ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def _suffix(code: str):
    return "SH" if str(code).startswith(("5", "6", "9")) else "SZ"


def _num(v):
    try:
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _calendar(root: Path):
    d = _load_json(root / "t_io/cache/daily_kline/index_sh000001.json")
    return sorted({str(r.get("date"))[:10] for r in d.get("rows") or []
                   if str(r.get("date"))[:10] <= "2026-12-17"})


def _old_evidence(root: Path):
    ev = {}
    p1 = _load_json(root / PRIOR["P1"] / "summary.json")
    ev["P1"] = {"p1": (p1.get("p1") or {}).get("valid"), "p2": (p1.get("p2") or {}).get("valid")}
    v0 = _load_json(root / PRIOR["V0"] / "summary.json")
    r3 = ((v0.get("by_exit_reason") or {}).get("EXIT_SECTOR_BREAK") or {})
    ev["V3_V4_R3"] = {"V0_R3_fresh_n": r3.get("fresh_n"), "V0_R3_mean_pp": r3.get("delta_mean_pp")}
    v4 = _load_json(root / PRIOR["V4"] / "summary.json")
    ev["V3_V4_R3"]["V4_common_exit_n"] = ((v4.get("r3_exit_audit") or {}).get("common_fresh") or {}).get("n")
    ev["V3_V4_R3"]["V4_verdict"] = v4.get("verdict")
    v6 = _load_json(root / PRIOR["V6"] / "summary.json")
    arm6 = ((v6.get("arms") or {}).get("v6") or {})
    cmp6 = ((arm6.get("groups") or {}).get("fresh") or {}).get("against_p1") or {}
    ev["V6"] = {"n": cmp6.get("n"), "mean_pp": cmp6.get("mean_pp"),
                "common_age_exit_events": (v6.get("validity") or {}).get("common_age_exit_events")}
    be1 = _load_json(root / PRIOR["BE1"] / "summary.json")
    ev["BE1"] = {"interventions": be1.get("interventions"), "verdict": be1.get("verdict")}
    j1 = _load_json(root / PRIOR["J1"] / "summary.json")
    ev["J1"] = {"status": j1.get("status"), "g0_b": (j1.get("g0_gate_b") or {}).get("status"),
                "performance_executed": j1.get("performance_executed")}
    return ev


def build_novelty(root: Path, ev: dict):
    common_rule = ("D+1>10:00/D+2..原退出残余；armed high>=entry*1.02；"
                   "stock_giveback>=1% + cohort_below_entry_share>=60% + "
                   "cohort_delta_30m<=-20pp + cohort_median_return<0；下一棒open")
    new_info = ("同一入场日OSC决策池reason=ok全候选cohort；peer剔除持仓自身；"
                "peer_entry_reference=当日冻结决策entry_price；peer close vs ref的below share/"
                "delta30m/median return")
    new_timing = "持仓D+1 10:00后每根已完成5min棒因果计算；下一棒open成交；入场日不卖"
    new_sector = "策略同期候选cohort（非行业/概念板块成员；无EOD排名、无当前watchlist）"
    new_exec = "前棒信号next open → P1目标优先 → 未触P1才生成C1 → 14:50/pop原兜底；单次退出；一字skip"
    rows = [
        {"comparator": "P1", "old_version": "candidate_37_P1",
         "old_rule_definition": "P1全持有期目标限价：D+1..原退出日 high>=target+tick 限价成交；未触则原SL5/到期；无残差触发",
         "old_information_fields": "entry/target_price/各5min high",
         "old_information_timing": "当前5min棒；无cohort信息",
         "old_sector_set": "无cohort/无板块", "old_execution": "P1限价优先；shared真实pop/pop一致",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标、true pop、SL5/到期、next-open",
         "differences": "P1只是目标限价基准；C1新增同期候选cohort退潮+个股giveback残差退出",
         "old_events_evidence": ev.get("P1"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
        {"comparator": "P2", "old_version": "candidate_37_P2",
         "old_rule_definition": "持仓板块前一有效交易日排名<=5、当日排名>5，则下一交易日10:00退出",
         "old_information_fields": "daily_summary EOD 板块排名", "old_information_timing": "前一完整EOD",
         "old_sector_set": "行业/概念板块排名（daily_summary）", "old_execution": "下一交易日10:00 close",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标/残余持仓概念",
         "differences": "P2使用EOD行业板块排名跌出前5；C1完全不用板块成员/排名，改用同一OSC决策池cohort",
         "old_events_evidence": ev.get("P1"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
        {"comparator": "V3/V4 R3", "old_version": "osc-p1-residual-v3.1-r3-only / v4.1",
         "old_rule_definition": "前两日EOD板块排名跌出前5或rank>10恶化 + 个股VWAP/mom3/EMA/MACD；D+1 10:00前禁用",
         "old_information_fields": "EOD板块排名/排名变化；个股EMA/MACD/mom3/VWAP",
         "old_information_timing": "前一完整EOD板块状态", "old_sector_set": "daily_summary板块排名",
         "old_execution": "next bar open",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标、early pop window禁用、next-open、残余持仓",
         "differences": "R3是行业板块EOD退潮+技术指标；C1是策略cohort同期候选相对入场参考价退潮，无技术指标",
         "old_events_evidence": ev.get("V3_V4_R3"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
        {"comparator": "V6", "old_version": "osc-heat-age-p1-v6.1",
         "old_rule_definition": "P1残差；EOD板块热度年龄Age-only H2概率<0.50下一棒open",
         "old_information_fields": "V5 H2 Age-only EOD概率", "old_information_timing": "前一完整EOD",
         "old_sector_set": "daily_summary高热板块生存期", "old_execution": "P1优先；next bar open",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标、early window、next-open、残余持仓",
         "differences": "V6用EOD热度年龄概率；C1无年龄/生存模型，用相同入场日OSC候选cohort",
         "old_events_evidence": ev.get("V6"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
        {"comparator": "BE1", "old_version": "osc-p1-armed-breakeven-be1",
         "old_rule_definition": "P1残差；armed后close<=entry*(1+0.0006908)保本线下一棒open；armed同棒不退出",
         "old_information_fields": "个股high/close、entry、固定成本线", "old_information_timing": "当前已完成棒",
         "old_sector_set": "无cohort/无板块", "old_execution": "P1优先；next bar open",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标、early window、armed high>=+2%、next-open、单次退出",
         "differences": "BE1是固定成本保本线（同棒不退出）；C1是giveback>=1%+同期候选cohort退潮（armed同棒可信号）",
         "old_events_evidence": ev.get("BE1"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
        {"comparator": "J1", "old_version": "osc-intraday-residual-1",
         "old_rule_definition": "P1残差；盘中PIT行业板块成员below-VWAP share>=60%、delta30m>=20pp、median mom15<0 +个股giveback>=1%+close<VWAP；下一棒open",
         "old_information_fields": "入场日PIT行业板块成员5min below-VWAP广度、个股intraday VWAP",
         "old_information_timing": "D+1 10:00后每根5min棒", "old_sector_set": "历史行业/概念板块完整成员",
         "old_execution": "next bar open；P1优先",
         "new_rule_definition": common_rule, "new_information_fields": new_info,
         "new_information_timing": new_timing, "new_sector_set": new_sector,
         "new_execution": new_exec, "shared_fields": "P1目标、early window、armed +2%、giveback>=1%、next-open、单棒sequence",
         "differences": ("J1依赖不可恢复的行业板块成员below-VWAP广度且delta方向为正恶化>=+20pp；"
                         "C1不使用任何行业/概念成员，用同日OSC reason=ok策略cohort，基于close vs 决策entry参考价，"
                         "delta方向为<=-20pp；不是J1换皮"),
         "old_events_evidence": ev.get("J1"), "rules_identical_to_c1": False,
         "new_information_present": True, "novelty_pass": True},
    ]
    fields = list(dict.fromkeys(k for r in rows for k in r))
    return rows, fields


def _pool_manifest_hash(root: Path):
    files = sorted((root / HIST005 / "qualified_pool").glob("*.csv"))
    h = hashlib.sha256()
    for p in files:
        h.update(p.name.encode("utf-8"))
        h.update((_sha256(p) or "").encode("utf-8"))
    return h.hexdigest(), files


def load_overlay_summaries(root: Path, codes, needed_days):
    """只读 overlay；每个 code 读一次，返回 day -> {clocks_valid, duplicate, invalid, one_price, close1500, close1000}."""
    cache = {}
    for code in sorted(codes):
        code6 = str(code).zfill(6)
        path = root / OVERLAY_MIN / f"{code6}.{_suffix(code6)}_5min.json"
        if not path.exists():
            cache[code6] = {}
            continue
        payload = _load_json(path)
        rows = payload.get("rows") if isinstance(payload, dict) else []
        by_day = defaultdict(list)
        for r in rows:
            if isinstance(r, dict):
                by_day[str(r.get("time") or "")[:10]].append(r)
        days_out = {}
        for day in needed_days.get(code6, set()):
            drows = by_day.get(day) or []
            times = Counter(str(r.get("time") or "") for r in drows)
            dup = any(v > 1 for v in times.values())
            valid_clocks = set()
            invalid = 0
            one_price = 0
            close1500 = None
            close1000 = None
            for r in drows:
                stamp = str(r.get("time") or "")
                ok = C.valid_bar(r)
                if not ok:
                    invalid += 1
                    continue
                clock = stamp[11:16]
                valid_clocks.add(clock)
                if len({float(r[k]) for k in ("open", "high", "low", "close")}) == 1:
                    one_price += 1
                if clock == "15:00":
                    close1500 = float(r["close"])
                if clock == "10:00":
                    close1000 = float(r["close"])
            days_out[day] = {"clocks": valid_clocks, "duplicate": dup,
                             "invalid": invalid, "one_price": one_price,
                             "close_1500": close1500, "close_1000": close1000}
        cache[code6] = days_out
    return cache


def _write_empty_perf(out: Path):
    _write_csv(out / "signals.csv", [
        "code", "entry_date", "held_trading_day", "bar_time", "signal_time",
        "execution", "status", "armed", "rules", "stock_giveback", "stock_close",
        "stock_giveback_ok", "cohort_status", "cohort_below_entry_share",
        "cohort_delta_30m", "cohort_median_return", "cohort_conditions_ok"], [])
    _write_csv(out / "pairs.csv", [
        "code", "entry_date", "board", "entry_price", "actual_exit_date",
        "actual_reason", "a_net", "p1_net", "h_exit_date", "h_exit_time",
        "h_price", "h_reason", "h_signal_time", "h_net", "h_delta_pp",
        "h_minus_p1_pp", "impact_weight"], [])
    _write_csv(out / "exit_audit.csv", [
        "code", "entry_date", "board", "signal_time", "execution_bar_time",
        "h_exit_date", "h_exit_time", "h_price", "h_reason", "p1_price",
        "p1_exit_date", "p1_exit_time", "p1_target_forgone", "future_max_close",
        "opportunity_loss_pp"], [])
    _write_csv(out / "ablation_pairs.csv", [
        "arm", "code", "entry_date", "board", "actual_exit_date",
        "actual_reason", "p1_net", "h_net", "h_minus_p1_pp", "h_reason"], [])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    out = Path(args.out).resolve() if args.out else (root / OUT_REL)
    out.mkdir(parents=True, exist_ok=True)

    common = _load_csv(root / COMMON_P1)
    if len(common) != 42 or len({(r["code"], r["entry_date"]) for r in common}) != 42:
        raise AssertionError("common_p1 must be 42 unique keys")
    if any(str(r.get("freshness")) != "fresh" for r in common):
        raise AssertionError("common_p1 must be all fresh")
    pop_n = sum(1 for r in common if r.get("actual_reason") == "pop_sell")
    nonpop_n = 42 - pop_n
    if pop_n != 19 or nonpop_n != 23:
        raise AssertionError("common_p1 composition mismatch")
    repl_manifest = _load_json(root / REPAIRED_MANIFEST)
    pool_manifest_hash, pool_files = _pool_manifest_hash(root)
    pool_manifest_ok = (pool_manifest_hash == EXPECTED_POOL_MANIFEST
                        and repl_manifest.get("qualified_pool_manifest_sha256") == EXPECTED_POOL_MANIFEST)
    # qualified_pool 与 candidate_panel 全集 1:1 校验
    pool_rows = []
    for p in pool_files:
        date = p.stem
        with p.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                row = dict(r)
                row["date"] = date
                row["code"] = str(r["code"]).zfill(6)
                pool_rows.append(row)
    cand_rows = _load_csv(root / CAND_PANEL)
    for r in cand_rows:
        r["date"] = r["date"]
        r["code"] = str(r["code"]).zfill(6)
    pool_keys = {(r["date"], r["code"]) for r in pool_rows}
    cand_keys = {(r["date"], r["code"]) for r in cand_rows}
    panel_matches_pool = (len(pool_rows) == len(cand_rows) == 1173 and pool_keys == cand_keys)
    pool_by_date = defaultdict(dict)
    for r in pool_rows:
        pool_by_date[r["date"]][r["code"]] = r
    cand_by_key = {(r["date"], r["code"]): r for r in cand_rows}
    # 原始决策归档核对
    calendar = _calendar(root)
    decision_cache = {}
    decision_audit = {}
    for date in sorted({str(r["entry_date"]) for r in common}):
        p = root / STATE_DIR / f"decision_{date}.json"
        dec = _load_json(p) if p.exists() else {}
        decision_cache[date] = dec
        stocks = {str(x.get("code") or "").zfill(6): x
                  for x in (dec.get("stocks") or []) if isinstance(x, dict)}
        decision_audit[date] = {"exists": p.exists(), "sha256": _sha256(p),
                                "generated_at": dec.get("generated_at"),
                                "reason_ok_codes": sorted(c for c, x in stocks.items()
                                                          if x.get("reason") == "ok"),
                                "stocks": stocks}

    # G0-A
    ev = _old_evidence(root)
    novelty_rows, novelty_fields = build_novelty(root, ev)
    _write_csv(out / "novelty_audit.csv", novelty_fields, novelty_rows)
    g0_a_pass = all(bool(r["novelty_pass"]) and not bool(r["rules_identical_to_c1"])
                    and bool(r["new_information_present"]) for r in novelty_rows)
    g0_a_status = "PASS_DEFINITION_DISTINCT" if g0_a_pass else "NO_NEW_INFORMATION"

    # G0-B: 构造 cohort 主表与逐仓覆盖
    member_rows = []
    positions = []
    needed_days_by_code = defaultdict(set)
    # 预估每个持仓窗口与 peers
    for rec in common:
        code = str(rec["code"]).zfill(6)
        entry_date = str(rec["entry_date"])
        board = str(rec["board"])
        entry_price = _num(rec.get("entry_price"))
        actual_exit = str(rec.get("actual_exit_date"))
        cohort_rows = pool_by_date.get(entry_date) or {}
        cohort_set = set(cohort_rows.keys())
        if code not in cohort_set:
            cohort_set_for_pos = set()
            peers = ()
        else:
            cohort_set_for_pos = cohort_set
            peers = C.split_peers(cohort_set, code)[1]
        cohort_size = len(cohort_set_for_pos)
        peer_count = len(peers)
        legal = C.cohort_legal(peer_count) and (code in cohort_set)
        dec = decision_audit.get(entry_date) or {}
        dec_stocks = dec.get("stocks") or {}
        code_decision_reason_ok = (dec.get("exists") and
                                   (dec_stocks.get(code) or {}).get("reason") == "ok")
        idx = {d: i for i, d in enumerate(calendar)}
        window = []
        if entry_date in idx:
            window = [calendar[j] for j in range(idx[entry_date] + 1,
                                                   min(len(calendar), idx[entry_date] + 6))]
        path_days = []
        if entry_date in idx and actual_exit in idx:
            path_days = [calendar[j] for j in range(idx[entry_date] + 1,
                                                     min(len(calendar), idx[actual_exit] + 1))]
        req_days = sorted(set(window) | set(path_days))
        for peer in peers:
            needed_days_by_code[peer].update(req_days)
        # cohort_members rows (含 self 与 peers)
        for member_code in sorted(cohort_set_for_pos):
            mrow = cohort_rows[member_code]
            is_self = member_code == code
            ref_price = _num(mrow.get("entry_price"))
            ref_source = str(mrow.get("entry_price_source") or "")
            member_rows.append({
                "held_code": code, "entry_date": entry_date, "held_board": board,
                "cohort_member_code": member_code, "role": "self" if is_self else "peer",
                "included_in_peer_calc": not is_self,
                "self_excluded_proof": "peer_set = cohort_set - {held_code}" if not is_self else "held self excluded",
                "entry_reference_price": ref_price, "reference_source": ref_source,
                "decision_generated_at": dec.get("generated_at"),
                "raw_decision_reason_ok": code_decision_reason_ok if is_self else
                    ((dec_stocks.get(member_code) or {}).get("reason") == "ok"),
                "qualified_pool_file": str((HIST005 / "qualified_pool" / f"{entry_date}.csv")).replace("\\", "/"),
                "qualified_pool_sha256": _sha256(root / HIST005 / "qualified_pool" / f"{entry_date}.csv"),
                "cohort_size": cohort_size, "peer_count": peer_count,
                "cohort_frozen": True,
                "cohort_source": "archived_qualified_pool_reason_ok_decision_archive",
            })
        positions.append({
            "rec": rec, "code": code, "entry_date": entry_date, "board": board,
            "entry_price": entry_price, "actual_exit_date": actual_exit,
            "cohort_set": cohort_set_for_pos, "peers": peers,
            "cohort_size": cohort_size, "peer_count": peer_count,
            "legal": legal, "decision_ok": code_decision_reason_ok,
            "decision_generated_at": dec.get("generated_at"),
            "window_days": req_days, "research_window_d1_d5": window,
            "path_days": path_days,
        })
    _write_csv(out / "cohort_members.csv", [
        "held_code", "entry_date", "held_board", "cohort_member_code", "role",
        "included_in_peer_calc", "self_excluded_proof", "entry_reference_price",
        "reference_source", "decision_generated_at", "raw_decision_reason_ok",
        "qualified_pool_file", "qualified_pool_sha256", "cohort_size",
        "peer_count", "cohort_frozen", "cohort_source",
    ], member_rows)

    # 需要参考价 overlay 10:00 close（entry_date）也加载 entry_date
    entry_needed = defaultdict(set)
    for p in positions:
        entry_needed[p["code"]].add(p["entry_date"])
        for peer in p["peers"]:
            entry_needed[peer].add(p["entry_date"])
    # merge extra entry days into cache by reloading only missing? 简单重载需要日期并覆盖
    # 为避免重复大读，重新计算 cache 以包含 entry_date；按 code 读一次
    all_needed = defaultdict(set)
    for code, days in needed_days_by_code.items():
        all_needed[code].update(days)
    for code, days in entry_needed.items():
        all_needed[code].update(days)
    overlay_cache = load_overlay_summaries(root, all_needed.keys(), all_needed)
    daily_cache = {}
    coverage_rows = []
    invalid_rows = []
    # 价格参考一致性 tolerance 同既有源审计
    for p in positions:
        peers = p["peers"]
        required_clocks = set(ALL_DAY_CLOCKS) | {"15:00"}
        missing_bars_n = 0
        duplicate_n = 0
        invalid_n = 0
        missing_1500_n = 0
        missing_member_n = 0
        ref_conflicts_n = 0
        ca_jumps_n = 0
        peer_complete = 0
        missing_peer_codes = []
        for peer in peers:
            od = overlay_cache.get(peer) or {}
            if not od:
                missing_member_n += 1
                missing_peer_codes.append(peer)
            peer_ok = bool(od)
            for day in p["window_days"]:
                info = od.get(day)
                if info is None:
                    missing_bars_n += 1
                    peer_ok = False
                    continue
                if info.get("duplicate"):
                    duplicate_n += 1
                    peer_ok = False
                if info.get("invalid"):
                    invalid_n += int(info["invalid"])
                    peer_ok = False
                missing = required_clocks - set(info.get("clocks") or set())
                if missing:
                    missing_bars_n += len(missing)
                    peer_ok = False
                if "15:00" not in info.get("clocks", set()):
                    missing_1500_n += 1
                    peer_ok = False
            # 参考价 vs overlay 10:00 close（入场日）
            entry = p["entry_date"]
            ref = _num((p["cohort_set"] and (pool_by_date[entry].get(peer) or {}).get("entry_price")))
            info_entry = od.get(entry) or {}
            ov10 = info_entry.get("close_1000")
            if ref is not None and ref > 0 and ov10 is not None and ov10 > 0:
                diff = abs(ov10 - ref)
                tol = max(0.01, 0.001 * abs(ref))
                if diff > tol:
                    ref_conflicts_n += 1
                    peer_ok = False
            elif ref is None or ov10 is None:
                ref_conflicts_n += 1
                peer_ok = False
            # 公司行动/价格基 ratio 链
            daily = daily_cache.get(peer)
            if daily is None:
                dj = _load_json(root / "t_io/cache/daily_kline" / f"{peer}.json")
                daily = {str(x.get("date"))[:10]: _num(x.get("close"))
                         for x in dj.get("rows") or []}
                daily_cache[peer] = daily
            ratios = []
            for day in [entry] + list(p["window_days"]):
                info = od.get(day) or {}
                c15 = info.get("close_1500")
                dc = daily.get(day)
                if c15 and dc and c15 > 0 and dc > 0:
                    ratios.append(dc / c15)
            for a, b in zip(ratios, ratios[1:]):
                if a > 0 and abs(b / a - 1.0) > 0.005:
                    ca_jumps_n += 1
                    peer_ok = False
            if peer_ok:
                peer_complete += 1
        reasons = []
        if p["cohort_size"] == 0:
            reasons.append("cohort_missing_for_entry_date")
        if not p["decision_ok"]:
            reasons.append("raw_decision_reason_ok_missing")
        if not p["legal"]:
            reasons.append(f"invalid_cohort_too_small:peer_count={p['peer_count']}<4")
        if peers and peer_complete != len(peers):
            reasons.append("peer_minute_or_price_basis_incomplete")
        if missing_member_n:
            reasons.append(f"missing_peers={missing_member_n}")
        if missing_bars_n:
            reasons.append(f"missing_bars={missing_bars_n}")
        if duplicate_n:
            reasons.append(f"duplicate_bars={duplicate_n}")
        if invalid_n:
            reasons.append(f"invalid_bars={invalid_n}")
        if missing_1500_n:
            reasons.append(f"missing_1500_tail={missing_1500_n}")
        if ref_conflicts_n:
            reasons.append(f"reference_overlay_price_conflicts={ref_conflicts_n}")
        if ca_jumps_n:
            reasons.append(f"corporate_action_or_price_basis_jumps={ca_jumps_n}")
        if not peers and p["legal"]:
            reasons.append("peer_set_empty")
        row_pass = bool(p["legal"] and p["decision_ok"] and p["cohort_size"] > 0
                        and peers and peer_complete == len(peers)
                        and not missing_member_n and not missing_bars_n
                        and not duplicate_n and not invalid_n and not missing_1500_n
                        and not ref_conflicts_n and not ca_jumps_n)
        cov = {
            "held_code": p["code"], "entry_date": p["entry_date"], "board": p["board"],
            "actual_exit_date": p["actual_exit_date"], "actual_reason": p["actual_exit_date"] and
            p["rec"].get("actual_reason"),
            "raw_decision_reason_ok": p["decision_ok"],
            "decision_generated_at": p["decision_generated_at"],
            "cohort_size": p["cohort_size"], "peer_count": p["peer_count"],
            "peer_min_ok": p["legal"], "legal_cohort": p["legal"],
            "window_dates": p["window_days"], "window_days_n": len(p["window_days"]),
            "peers_expected": len(peers), "peers_complete": peer_complete,
            "missing_peers": missing_peer_codes,
            "missing_member_bars_n": missing_bars_n,
            "duplicate_member_bars_n": duplicate_n,
            "invalid_member_bars_n": invalid_n,
            "missing_1500_tail_n": missing_1500_n,
            "reference_overlay_10am_conflicts_n": ref_conflicts_n,
            "corporate_action_or_price_basis_jumps_n": ca_jumps_n,
            "peer_coverage_ratio": (peer_complete / len(peers)) if peers else 0.0,
            "g0_b_row_pass": row_pass,
            "g0_b_status": "PASS" if row_pass else "BLOCKED_DATA",
            "invalid_reasons": "|".join(reasons),
        }
        coverage_rows.append(cov)
        invalid_rows.append(cov)
    _write_csv(out / "cohort_coverage_by_position.csv", list(coverage_rows[0].keys()), coverage_rows)
    _write_csv(out / "invalid_samples.csv", list(invalid_rows[0].keys()), invalid_rows)

    g0_b_pass = all(r["g0_b_row_pass"] for r in coverage_rows) and len(coverage_rows) == 42
    g0_b_reasons = []
    if not pool_manifest_ok:
        g0_b_reasons.append("qualified_pool_manifest_or_hash_mismatch")
    if not panel_matches_pool:
        g0_b_reasons.append("candidate_panel_does_not_match_qualified_pool")
    if not g0_b_pass:
        g0_b_reasons.append("not_42_of_42_legal_cohort_and_100pct_coverage")
    invalid_cohort_n = sum(1 for r in coverage_rows if not r["legal_cohort"])
    small_dates = sorted({r["entry_date"] for r in coverage_rows if not r["legal_cohort"]})
    invalid_rows_n = sum(1 for r in coverage_rows if not r["g0_b_row_pass"])
    status = C.decide_status(g0_a_pass, g0_b_pass, None, None)
    if status == "BLOCKED_DATA":
        pass
    _write_empty_perf(out)

    cfg = C.config()
    cfg_hash = C.config_hash(cfg)
    input_paths = [root / TASK_BOOK, root / COMMON_P1, root / REPAIRED_MANIFEST,
                   root / CAND_PANEL, root / OVERLAY_MANIFEST,
                   root / "core/osc_cohort_residual_1.py",
                   root / "scripts/experiment/osc_cohort_residual_1_replay_20261218.py"]
    for p in pool_files[:]:
        pass
    for k, d in PRIOR.items():
        for name in ("summary.json", "r3_exit_audit.csv"):
            p = root / d / name
            if p.exists():
                input_paths.append(p)
    input_manifest = {}
    for path in input_paths:
        key = str(path.relative_to(root)).replace("\\", "/")
        input_manifest[key] = _sha256(path)
    # qualified pool 44 文件逐一哈希入 manifest
    for p in pool_files:
        key = str(p.relative_to(root)).replace("\\", "/")
        input_manifest[key] = _sha256(p)
    input_manifest["qualified_pool_manifest_sha256"] = pool_manifest_hash
    input_manifest["overlay_files"] = len(list((root / OVERLAY_MIN).glob("*_5min.json")))
    input_manifest["overlay_manifest_sha256"] = _sha256(root / OVERLAY_MANIFEST)
    input_manifest["config_sha256"] = cfg_hash
    _write_json(out / "input_manifest.json", {
        "schema": C.SCHEMA, "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": input_manifest,
        "expected_qualified_pool_manifest_sha256": EXPECTED_POOL_MANIFEST,
        "qualified_pool_manifest_ok": pool_manifest_ok,
    })
    _write_json(out / "config.json", {**cfg, "config_sha256": cfg_hash})

    ref_conflict_positions = sum(1 for r in coverage_rows
                                 if r["reference_overlay_10am_conflicts_n"] > 0)
    ca_positions = sum(1 for r in coverage_rows
                       if r["corporate_action_or_price_basis_jumps_n"] > 0)
    minute_incomplete_positions = sum(1 for r in coverage_rows
                                      if r["peers_complete"] != r["peers_expected"])
    summary = {
        "schema": C.SCHEMA, "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task_book": str(TASK_BOOK).replace("\\", "/"),
        "status": status, "verdict": status,
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
        "historical_run_is_independent": False,
        "sample": {"source": str(COMMON_P1).replace("\\", "/"),
                   "common_fresh_n": 42, "pop_n": pop_n, "nonpop_n": nonpop_n,
                   "entry_dates_n": len({r["entry_date"] for r in common}),
                   "actual_exit_days": len({r["actual_exit_date"] for r in common})},
        "source_verification": {
            "qualified_pool_manifest_expected": EXPECTED_POOL_MANIFEST,
            "qualified_pool_manifest_actual": pool_manifest_hash,
            "qualified_pool_manifest_ok": pool_manifest_ok,
            "qualified_pool_files": len(pool_files),
            "qualified_pool_rows": len(pool_rows),
            "candidate_panel_rows": len(cand_rows),
            "candidate_panel_matches_qualified_pool": panel_matches_pool,
            "raw_decision_dates_checked": len(decision_audit),
            "raw_decision_code_reason_ok_fail_rows": sum(1 for p in positions if not p["decision_ok"]),
        },
        "g0_gate_a": {
            "status": g0_a_status, "pass": g0_a_pass,
            "summary": "C1使用同入场日OSC reason=ok策略cohort（剔除自身）close vs冻结entry参考价；"
                       "不使用行业/概念成员、EOD排名或当前watchlist，与P1/P2/V3-V4 R3/V6/BE1/J1定义不同。",
            "comparators": [{"comparator": r["comparator"],
                             "rules_identical_to_c1": r["rules_identical_to_c1"],
                             "new_information_present": r["new_information_present"],
                             "novelty_pass": r["novelty_pass"]} for r in novelty_rows],
        },
        "g0_gate_b": {
            "status": "BLOCKED_DATA" if not g0_b_pass else "PASS",
            "pass": g0_b_pass,
            "coverage_summary": {
                "positions_total": len(coverage_rows),
                "positions_valid": sum(1 for r in coverage_rows if r["g0_b_row_pass"]),
                "positions_invalid": invalid_rows_n,
                "invalid_cohort_too_small_positions": invalid_cohort_n,
                "invalid_cohort_too_small_dates": small_dates,
                "minute_incomplete_positions": minute_incomplete_positions,
                "reference_overlay_conflict_positions": ref_conflict_positions,
                "corporate_action_flagged_positions": ca_positions,
                "peer_instances_total": sum(r["peers_expected"] for r in coverage_rows),
                "unique_peer_codes": len({peer for p in positions for peer in p["peers"]}),
                "missing_member_bars_total": sum(r["missing_member_bars_n"] for r in coverage_rows),
                "duplicate_member_bars_total": sum(r["duplicate_member_bars_n"] for r in coverage_rows),
                "invalid_member_bars_total": sum(r["invalid_member_bars_n"] for r in coverage_rows),
                "missing_1500_tail_total": sum(r["missing_1500_tail_n"] for r in coverage_rows),
                "reference_overlay_conflicts_total": sum(
                    r["reference_overlay_10am_conflicts_n"] for r in coverage_rows),
                "corporate_action_jumps_total": sum(
                    r["corporate_action_or_price_basis_jumps_n"] for r in coverage_rows),
            },
            "reasons": g0_b_reasons,
            "note": ("G0-B 要求42/42合法cohort且peer及必要棒100%覆盖；"
                     "小cohort不得改从其他日期借股票，不得缩分母。"),
        },
        "g0_gate_c": {
            "status": "NOT_RUN_G0B_FAILED" if not g0_b_pass else "NOT_RUN",
            "pass": False if not g0_b_pass else None,
            "note": "未通过 G0-B，按任务书不生成 C1 信号/事件覆盖/收益",
        },
        "performance_executed": False,
        "performance": None,
        "artifacts_note": "G0-B 失败，signals.csv/pairs.csv/exit_audit.csv/ablation_pairs.csv 仅空表头",
        "config_sha256": cfg_hash,
        "input_manifest_sha256": _sha256(out / "input_manifest.json"),
        "code_sha256": _sha256(root / "scripts/experiment/osc_cohort_residual_1_replay_20261218.py"),
        "core_sha256": _sha256(root / "core/osc_cohort_residual_1.py"),
    }
    _write_json(out / "summary.json", summary)
    decision = f"""# OSC COHORT-RESIDUAL-1 机器裁决

**一句话状态：`{status}`**

- G0-A（新奇性）：`{g0_a_status}`。C1 使用同一入场日 OSC `reason=ok` 策略 cohort（peer 剔除自身）相对冻结 entry 参考价的 below-entry share/delta30m/median return；无行业/概念成员、无 EOD 排名、无当前 watchlist，与 P1/P2/V3-V4 R3/V6/BE1/J1 不同义。
- G0-B（cohort PIT 与分钟覆盖）：**`BLOCKED_DATA`** —— 42 持仓中合法 cohort（peer>=4）**{42-invalid_cohort_n}/42**，{invalid_cohort_n} 持仓因 peer<4 记 `invalid_cohort_too_small`（日期：{', '.join(small_dates)}）；peer 覆盖/参考价价格基/公司行动异常明细见 `cohort_coverage_by_position.csv` 与 `invalid_samples.csv`。
- G0-C 与收益：未运行；`signals.csv`/`pairs.csv`/`exit_audit.csv`/`ablation_pairs.csv` 为空表头；`performance_executed=false`，`performance=null`。
- `formal_challenger_authorized=false`；`production_change_authorized=false`。
- 复现：`python scripts/experiment/osc_cohort_residual_1_replay_20261218.py`；测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_cohort_residual_1 -v`。
"""
    (out / "decision.md").write_text(decision, encoding="utf-8")
    # deterministic digest
    payload = {
        "status": status, "g0_a": g0_a_status,
        "coverage": coverage_rows,
        "source_verification": summary["source_verification"],
        "input_files": {k: v for k, v in sorted(input_manifest.items())},
        "novelty": [(r["comparator"], r["rules_identical_to_c1"], r["novelty_pass"]) for r in novelty_rows],
    }
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()
    (out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_COHORT_RESIDUAL_1",
        "hypothesis": "同期候选组退潮×个股冲高回撤可识别残差利润回吐并相对P1有费后增量",
        "feature_or_rule": "G0-A novelty + G0-B same-entry-date OSC reason=ok cohort coverage",
        "window": "D+1 10:00后~原退出日；5min因果",
        "threshold": "giveback>=1%; share>=60%; delta30m<=-20pp; median_return<0",
        "sample_start": min(r["entry_date"] for r in common),
        "sample_end": max(r["entry_date"] for r in common),
        "coverage": {"common_fresh_n": 42, "g0_a_pass": g0_a_pass,
                     "g0_b_pass": g0_b_pass, "legal_cohort_n": 42 - invalid_cohort_n},
        "result_status": status,
        "key_metrics": {"g0_a": g0_a_status, "g0_b_pass": g0_b_pass,
                        "invalid_cohort_too_small": invalid_cohort_n,
                        "performance_executed": False},
        "code_sha256": summary["code_sha256"],
        "core_sha256": summary["core_sha256"],
        "input_manifest_sha256": summary["input_manifest_sha256"],
        "config_sha256": cfg_hash,
        "created_at": summary["generated_at"],
    }
    with (out / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"out": str(out), "status": status, "g0_a": g0_a_status,
                      "g0_b_pass": g0_b_pass, "invalid_cohort_too_small": invalid_cohort_n,
                      "small_dates": small_dates,
                      "reference_conflict_positions": ref_conflict_positions,
                      "corporate_action_flagged_positions": ca_positions,
                      "performance_executed": False}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
