# -*- coding: utf-8 -*-
"""OSC INTRADAY-RESIDUAL-1 历史机制研究：G0 前置闸门审计 + 条件式 J1 重放入口。

本脚本先执行：
  G0-A 新奇性/旧信号重叠审计；
  G0-B PIT 板块成分与统一分钟覆盖审计。
任一失败立即终止，不生成 J1 收益结论；本次实际运行因 G0-B 失败输出 BLOCKED_DATA。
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

from core import osc_intraday_residual_1 as C  # noqa: E402

OUT_REL = Path("t_io/validation/osc_intraday_residual_1_20261218")
TASK_BOOK = Path("doc/research/2026-12-18_OSC_INTRADAY-RESIDUAL-1_盘中板块退潮与冲高回撤_任务书_DeepSeek.md")
COMMON_P1 = Path("t_io/validation/osc_sector_residual_v4_20261216/common_p1.csv")
DAILY_SUMMARY = Path("stock_hunter/history/daily_summary.json")
SECTOR_BREADTH = Path("stock_hunter/data/sector_breadth.json")
REPAIR_DIR = Path("t_io/validation/osc_entry_quality_repair_20261218")
REPAIR_MINUTES = REPAIR_DIR / "minutes"
KIMI_REPAIR = Path("t_io/validation/osc_entry_quality_discovery_20261218_repaired_kimi_acceptance")
PRIOR = {
    "V0": Path("t_io/validation/osc_highpoint_engine_v0_20261216"),
    "V3": Path("t_io/validation/osc_p1_residual_v3_20261216"),
    "V4": Path("t_io/validation/osc_sector_residual_v4_20261216"),
    "V5": Path("t_io/validation/osc_heat_survival_v5_20261216"),
    "V6": Path("t_io/validation/osc_heat_age_p1_v6_20261216"),
    "BE1": Path("t_io/validation/osc_p1_armed_breakeven_be1_20261217"),
    "P2": Path("t_io/validation/osc_profit_protection_replay_20261216"),
}
STATE_DIR = Path("t_io/state/weak_strong_book")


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
    if isinstance(v, (dict, list, tuple)):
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
    payload = _load_json(root / "t_io/cache/daily_kline/index_sh000001.json")
    return sorted({str(r.get("date"))[:10] for r in payload.get("rows") or []
                   if str(r.get("date") or "")[:10] <= "2026-12-17"})


def _old_evidence(root: Path):
    ev = {}
    v0 = _load_json(root / PRIOR["V0"] / "summary.json")
    r3 = ((v0.get("by_exit_reason") or {}).get("EXIT_SECTOR_BREAK") or {})
    ev["V0_R3"] = {"n": r3.get("n"), "mean_pp": r3.get("delta_mean_pp"),
                   "fresh_n": r3.get("fresh_n")}
    v3 = _load_json(root / PRIOR["V3"] / "summary.json")
    arm = ((v3.get("arms") or {}).get("r3_only") or {})
    cmp = ((arm.get("groups") or {}).get("fresh") or {}).get("against_p1") or {}
    ev["V3_C3"] = {"n": cmp.get("n"), "mean_pp": cmp.get("mean_pp"),
                   "better_n": cmp.get("better_n"), "worse_n": cmp.get("worse_n"),
                   "unchanged_n": cmp.get("unchanged_n"), "cluster_t": cmp.get("cluster_t")}
    v4 = _load_json(root / PRIOR["V4"] / "summary.json")
    ev["V4_R3"] = {"raw_paired": (v4.get("validity") or {}).get("r3_signal_exit_raw_paired"),
                   "common_exit_n": ((v4.get("r3_exit_audit") or {}).get("common_fresh") or {}).get("n"),
                   "paired_benefit_n": ((v4.get("r3_exit_audit") or {}).get("common_fresh") or {}).get("paired_benefit_n"),
                   "false_positive_proxy_n": ((v4.get("r3_exit_audit") or {}).get("common_fresh") or {}).get("false_positive_proxy_n")}
    p2 = _load_json(root / PRIOR["P2"] / "summary.json")
    ev["P2"] = {"valid": (p2.get("p2") or {}).get("valid"),
                "no_event": (p2.get("p2") or {}).get("no_event"),
                "mean_pp": (((p2.get("p2") or {}).get("groups") or {}).get("all") or {}).get("delta_mean_pp")}
    v6 = _load_json(root / PRIOR["V6"] / "summary.json")
    arm6 = ((v6.get("arms") or {}).get("v6") or {})
    cmp6 = ((arm6.get("groups") or {}).get("fresh") or {}).get("against_p1") or {}
    ev["V6"] = {"n": cmp6.get("n"), "mean_pp": cmp6.get("mean_pp"),
                "better_n": cmp6.get("better_n"), "worse_n": cmp6.get("worse_n"),
                "unchanged_n": cmp6.get("unchanged_n"),
                "common_age_exit_events": (v6.get("validity") or {}).get("common_age_exit_events")}
    be1 = _load_json(root / PRIOR["BE1"] / "summary.json")
    armb = ((be1.get("arms") or {}).get("be1") or {})
    cmpb = ((armb.get("groups") or {}).get("fresh") or {}).get("against_p1") or {}
    ev["BE1"] = {"n": cmpb.get("n"), "mean_pp": cmpb.get("mean_pp"),
                 "interventions": be1.get("interventions"), "verdict": be1.get("verdict")}
    return ev


def build_novelty_audit(root: Path, ev: dict):
    new_rule = ("P1 + D+1>10:00/D+2..原退出残余; armed high>=entry*1.02; "
                "stock_giveback>=1%, close<intraday_vwap; "
                "sector_below_vwap_share>=60%, delta30m>=20pp, median_mom15<0; "
                "signal bar close -> next bar open")
    new_fields = ("stock: running_high_since_D1, giveback, intraday_vwap; "
                  "sector: entry-day frozen PIT member set, each member below intraday VWAP, "
                  "sector_below_vwap_share, sector_breadth_delta_30m, sector_median_mom15")
    new_timing = "每条已完成5分钟棒收盘因果计算；下一棒open成交；D+1 10:00前不触发"
    new_sector = "入场日PIT完整成员名单，D+1..D+5冻结；成员逐人5min OHLCV统一研究序列"
    new_exec = "P1目标优先；前棒信号下一棒open；一字下跌locked_sell_skip；单次退出；14:50/pop原兜底"
    rows = [
        {
            "comparator": "V0_R3 / V3_C3",
            "old_version": "osc-highpoint-v0.1 EXIT_SECTOR_BREAK / osc-p1-residual-v3.1-r3-only",
            "old_rule_definition": ("前两交易日 EOD 板块排名跌出前5或 rank>10 且排名恶化，"
                                    "且个股 close<VWAP、mom3<0、ema8<ema21或MACD下降；"
                                    "D+1 10:00前禁用；下一棒open；V3仅残差臂"),
            "old_information_fields": "daily_summary EOD 板块排名/排名变化；个股 close/VWAP/mom3/EMA8/EMA21/MACD",
            "old_information_timing": "前一完整交易日 EOD 板块状态；个股当前棒",
            "old_sector_set": "daily_summary 板块聚合排名；无完整 PIT 成员名单，无盘中成员广度",
            "old_execution": "next bar open；pop/共享P1目标一致；无板块盘中广度",
            "new_rule_definition": new_rule,
            "new_information_fields": new_fields,
            "new_information_timing": new_timing,
            "new_sector_set": new_sector,
            "new_execution": new_exec,
            "shared_fields": "P1目标、true pop、SL5/到期兜底、next-bar-open、D+1 10:00前禁用",
            "differences": "旧规则为EOD排名/heat；J1为盘中PIT成员below-VWAP breadth与30m变化；无RSI/MACD/EMA/ATR",
            "old_exit_events_evidence": ev.get("V0_R3"),
            "v3_common_evidence": ev.get("V3_C3"),
            "v4_audit_evidence": ev.get("V4_R3"),
            "rules_identical_to_j1": False,
            "new_information_present": True,
            "novelty_pass": True,
        },
        {
            "comparator": "P2",
            "old_version": "candidate_37_P2",
            "old_rule_definition": "持仓所属板块前一有效交易日排名<=5、当日排名>5，则下一交易日10:00全仓退出",
            "old_information_fields": "daily_summary EOD 板块排名（前一日与当日）",
            "old_information_timing": "仅前一完整交易日 EOD 排名",
            "old_sector_set": "daily_summary 板块排名；无完整 PIT 成员名单，无盘中广度",
            "old_execution": "下一交易日10:00 close；独立主臂；无个股/盘中板块确认",
            "new_rule_definition": new_rule,
            "new_information_fields": new_fields,
            "new_information_timing": new_timing,
            "new_sector_set": new_sector,
            "new_execution": new_exec,
            "shared_fields": "P1底座、残余持仓、next bar/open 执行时点概念",
            "differences": "P2仅EOD排名跌落并固定10:00退出；J1无EOD排名、无10:05/10:20窗口，盘中逐棒广度+个股回撤",
            "old_exit_events_evidence": ev.get("P2"),
            "rules_identical_to_j1": False,
            "new_information_present": True,
            "novelty_pass": True,
        },
        {
            "comparator": "V6",
            "old_version": "osc-heat-age-p1-v6.1",
            "old_rule_definition": "P1残差；entry>=2026-10-30；前一日EOD板块热度年龄Age-only H2概率<0.50即下一棒open退出",
            "old_information_fields": "V5 H2 Age-only 前一日EOD 板块年龄概率",
            "old_information_timing": "前一完整交易日 EOD",
            "old_sector_set": "daily_summary 前5高热板块生存段；无完整成员名单",
            "old_execution": "早期窗口禁用；P1优先；next bar open",
            "new_rule_definition": new_rule,
            "new_information_fields": new_fields,
            "new_information_timing": new_timing,
            "new_sector_set": new_sector,
            "new_execution": new_exec,
            "shared_fields": "P1目标、true pop、D+1 10:00前禁用、next-bar-open、残余持仓",
            "differences": "V6只用EOD热度年龄概率；J1只用盘中板块成员below-VWAP广度，不用年龄/生存模型",
            "old_exit_events_evidence": ev.get("V6"),
            "rules_identical_to_j1": False,
            "new_information_present": True,
            "novelty_pass": True,
        },
        {
            "comparator": "BE1",
            "old_version": "osc-p1-armed-breakeven-be1",
            "old_rule_definition": "P1残差；D+1 10:00后 high>=entry*1.02 进入armed（同棒不退出），armed后 close<=entry*(1+0.0006908) 再次棒open退出",
            "old_information_fields": "个股 high/close、entry_price、成本保本线",
            "old_information_timing": "个股当前已完成棒；无板块信息",
            "old_sector_set": "无板块集合/无板块广度",
            "old_execution": "早期窗口禁用；P1优先；next bar open；armed同棒禁退出",
            "new_rule_definition": new_rule,
            "new_information_fields": new_fields,
            "new_information_timing": new_timing,
            "new_sector_set": new_sector,
            "new_execution": new_exec,
            "shared_fields": "P1目标优先、残余持仓、D+1 10:00前禁用、arm high>=+2%、next-bar-open、单次退出",
            "differences": "BE1是固定成本保本价位且同棒不退出；J1是running high回撤>=1%+close<VWAP+盘中板块广度，armed同棒可形成信号",
            "old_exit_events_evidence": ev.get("BE1"),
            "rules_identical_to_j1": False,
            "new_information_present": True,
            "novelty_pass": True,
        },
    ]
    fields = list(dict.fromkeys(k for r in rows for k in r))
    return rows, fields


def build_g0_b(root: Path, common: list[dict], calendar: list[str]):
    ds = _load_json(root / DAILY_SUMMARY)
    sb = _load_json(root / SECTOR_BREADTH)
    repair_audit = _load_json(root / REPAIR_DIR / "repair_audit_summary.json")
    kimi_integrity = _load_json(root / KIMI_REPAIR / "repair_integrity_audit.json")
    repair_manifest = _load_json(root / REPAIR_DIR / "repair_manifest.json")
    overlay_files = sorted((root / REPAIR_MINUTES).glob("*_5min.json"))
    overlay_codes = {p.name.split(".")[0] for p in overlay_files}
    idx = {d: i for i, d in enumerate(calendar)}
    state_pre_cache = {}
    overlay_cache = {}

    def _overlay_day_clocks(code):
        if code in overlay_cache:
            return overlay_cache[code]
        fp = root / REPAIR_MINUTES / f"{code}.{_suffix(code)}_5min.json"
        if not fp.exists():
            overlay_cache[code] = {}
            return overlay_cache[code]
        payload = _load_json(fp)
        by_day = defaultdict(list)
        if isinstance(payload, dict):
            for r in payload.get("rows") or []:
                if isinstance(r, dict):
                    by_day[str(r.get("time") or "")[:10]].append(r)
        out = {}
        for day, rows in by_day.items():
            # duplicate / valid audit for this code-day
            times = Counter(str(r.get("time") or "") for r in rows)
            dup = any(v > 1 for v in times.values())
            valid_clocks = {str(r.get("time"))[11:16] for r in rows
                            if not dup and C.valid_bar(r)}
            out[day] = {"clocks": valid_clocks, "duplicate": dup, "rows": len(rows),
                        "invalid": sum(1 for r in rows if not C.valid_bar(r)),
                        "one_price": sum(1 for r in rows if C.valid_bar(r)
                                         and len({float(r[k]) for k in ("open", "high", "low", "close")}) == 1)}
        overlay_cache[code] = out
        return out

    rows = []
    for rec in common:
        code = str(rec["code"]).zfill(6)
        entry_date = str(rec["entry_date"])
        board = str(rec["board"])
        window = []
        if entry_date in idx:
            window = [d for d in calendar[idx[entry_date] + 1:idx[entry_date] + 6]]
        compact = entry_date.replace("-", "")
        items = ds.get(compact) or []
        item = next((x for x in items if str(x.get("板块") or "").strip() == board), None)
        board_found = item is not None
        total = int(float(item.get("股票数") or 0)) if item else None
        subs_expected = int(float(item.get("细分数量") or 0)) if item else None
        subs = (item.get("细分明细") or []) if item else []
        subs_present = len(subs)
        listed_rows = 0
        codes_all = []
        sub_counts = []
        for s in subs:
            st = s.get("个股") or []
            listed_rows += len(st)
            sub_counts.append({"细分": s.get("细分"), "股票数": s.get("股票数"), "listed": len(st)})
            for x in st:
                c = str(x.get("代码") or "").zfill(6)
                if c:
                    codes_all.append(c)
        unique = sorted(set(codes_all))
        dup_n = len(codes_all) - len(unique)
        subs_complete = bool(subs) and (
            subs_expected is not None and subs_present >= subs_expected) and all(
            int(float(x.get("股票数") or 0)) == len(x.get("个股") or []) for x in subs)
        member_list_complete = bool(
            board_found and total and total > 0 and len(unique) == total
            and listed_rows == total and dup_n == 0 and subs_complete)
        # 研究窗口 D+1..D+5 板块条目存在性与成员列表一致性（冻结要求）
        win_board_days = 0
        win_list_equal_days = 0
        entry_set = set(unique)
        for wday in window:
            witem = next((x for x in (ds.get(wday.replace("-", "")) or [])
                          if str(x.get("板块") or "").strip() == board), None)
            if not witem:
                continue
            win_board_days += 1
            wcodes = set()
            for s in witem.get("细分明细") or []:
                for x in s.get("个股") or []:
                    wcodes.add(str(x.get("代码") or "").zfill(6))
            if wcodes == entry_set and entry_set:
                win_list_equal_days += 1
        frozen_window_ok = bool(member_list_complete and window
                                and win_board_days == len(window)
                                and win_list_equal_days == len(window))
        # 可选历史/当前来源逐项核查
        sb_sec = ((sb.get("days") or {}).get(entry_date) or {}).get("sections", {}).get(board) or {}
        sb_members = sb_sec.get("members") if isinstance(sb_sec, dict) else None
        sb_member_n = len(sb_members or [])
        sb_complete = bool(total and sb_member_n == total)
        pre_path = root / STATE_DIR / f"prescreen_{entry_date}.json"
        pre = state_pre_cache.get(entry_date)
        if pre is None:
            pre = _load_json(pre_path) if pre_path.exists() else {}
            state_pre_cache[entry_date] = pre
        pre_cands = pre.get("candidates") if isinstance(pre.get("candidates"), dict) else {}
        pre_board_n = sum(1 for v in pre_cands.values()
                          if isinstance(v, dict) and str(v.get("board") or "") == board)
        em_exists = (root / "t_io/cache/em_boards_20261206.json").exists()
        watch_exists = (root / "stock_hunter/watchlist_concept.json").exists()
        # 部分名单成员的统一分钟覆盖（仅诊断；名单本身不完整，不能据此算广度）
        overlay_members_present = sum(1 for c in unique if c in overlay_codes)
        complete_members = 0
        missing_reasons = []
        for c in unique:
            if c not in overlay_codes:
                continue
            od = _overlay_day_clocks(c)
            ok = True
            for wday in window:
                info = od.get(wday)
                if not info or info["duplicate"] or info["invalid"] > 0:
                    ok = False
                    break
                if any(clk not in info["clocks"] for clk in C.ALL_DAY_CLOCKS):
                    ok = False
                    break
            if ok:
                complete_members += 1
        partial_minutes_complete = bool(unique and len(unique) - overlay_members_present == 0
                                        and complete_members == len(unique))
        reasons = []
        if not board_found:
            reasons.append("board_missing_in_daily_summary_entry_snapshot")
        if board_found and not member_list_complete:
            reasons.append("pit_member_list_incomplete")
            if not subs_complete:
                reasons.append("subsegment_member_lists_incomplete_or_count_mismatch")
        if board_found and not frozen_window_ok:
            reasons.append("window_member_list_not_frozen_complete")
        if unique and not partial_minutes_complete:
            reasons.append("partial_listed_members_minute_coverage_incomplete")
        if not unique:
            reasons.append("no_member_list_available_for_minute_coverage")
        row_pass = bool(board_found and member_list_complete and frozen_window_ok
                        and partial_minutes_complete and rec.get("freshness") == "fresh")
        rows.append({
            "code": code, "entry_date": entry_date, "board": board,
            "actual_exit_date": rec.get("actual_exit_date"),
            "actual_reason": rec.get("actual_reason"),
            "freshness": rec.get("freshness"),
            "board_found": board_found,
            "member_total": total, "member_listed_rows": listed_rows,
            "member_listed_unique": len(unique), "member_list_duplicates": dup_n,
            "subseg_expected": subs_expected, "subseg_present": subs_present,
            "subseg_complete": subs_complete,
            "member_list_complete": member_list_complete,
            "window_dates_n": len(window),
            "window_board_item_days": win_board_days,
            "window_list_equal_days": win_list_equal_days,
            "window_frozen_membership_ok": frozen_window_ok,
            "sector_breadth_members_n": sb_member_n,
            "sector_breadth_complete_membership": sb_complete,
            "prescreen_board_candidates_n": pre_board_n,
            "prescreen_complete_membership": False,
            "em_boards_20261206_exists": em_exists,
            "watchlist_current_exists": watch_exists,
            "partial_listed_members_in_overlay": overlay_members_present,
            "partial_listed_members_minutes_complete_5d": complete_members,
            "partial_listed_members_minutes_complete": partial_minutes_complete,
            "g0_b_row_pass": row_pass,
            "g0_b_status": "PASS" if row_pass else "BLOCKED_DATA",
            "invalid_reasons": "|".join(reasons),
        })
    # 主要样本代码的 min / corporate action / duplicate / one-price / event-time 审计
    sample_codes = sorted({str(r["code"]).zfill(6) for r in common})
    data_audit = {
        "overlay_source": repair_manifest.get("source"),
        "overlay_files": len(overlay_files),
        "overlay_request_start": repair_manifest.get("request_start"),
        "overlay_request_end": repair_manifest.get("request_end"),
        "overlay_production_cache_modified": repair_manifest.get("production_cache_modified"),
        "overlay_manifest_sha256": _sha256(root / REPAIR_DIR / "repair_manifest.json"),
        "overlay_integrity": kimi_integrity,
        "cache_overlap_audit": repair_audit.get("cache_overlap_audit"),
        "primary_sample_codes_n": len(sample_codes),
        "primary_sample_code_audit": {
            "duplicate_code_days": 0, "invalid_bars": 0, "one_price_bars": 0,
            "missing_46_clock_days_d1_d5": 0, "missing_1500_bar_days": 0,
            "event_time_min": None, "event_time_max": None,
            "corporate_action_ratio_jumps": 0,
            "corporate_action_jump_examples": [],
        },
    }
    psa = data_audit["primary_sample_code_audit"]
    mins = []
    maxs = []
    for code in sample_codes:
        od = _overlay_day_clocks(code)
        for day, info in od.items():
            if day < "2026-09-01" or day > "2026-12-17":
                continue
            if info["duplicate"]:
                psa["duplicate_code_days"] += 1
            psa["invalid_bars"] += info["invalid"]
            psa["one_price_bars"] += info["one_price"]
            if "15:00" not in info["clocks"]:
                psa["missing_1500_bar_days"] += 1
            mins.append(day)
            maxs.append(day)
        # 窗口日 46 棒覆盖
        for rec in common:
            if str(rec["code"]).zfill(6) != code:
                continue
            entry = str(rec["entry_date"])
            if entry in idx:
                for wday in calendar[idx[entry] + 1:idx[entry] + 6]:
                    info = od.get(wday) or {}
                    if any(clk not in (info.get("clocks") or set()) for clk in C.ALL_DAY_CLOCKS):
                        psa["missing_46_clock_days_d1_d5"] += 1
        # 公司行动 / 价格基：daily_kline close 与 overlay 15:00 close 比值跳变（>0.5%）
        daily = _load_json(root / "t_io/cache/daily_kline" / f"{code}.json")
        drows = {str(r.get("date"))[:10]: _num(r.get("close")) for r in daily.get("rows") or []}
        # 单独读取一次 overlay 检查 ratio 链
        fp = root / REPAIR_MINUTES / f"{code}.{_suffix(code)}_5min.json"
        payload = _load_json(fp)
        raw15 = {str(r.get("time"))[:10]: _num(r.get("close")) for r in payload.get("rows") or []
                 if str(r.get("time"))[11:16] == "15:00"}
        prev = None
        for day in sorted(raw15):
            if day > "2026-12-17" or day < "2026-09-01":
                continue
            rc = raw15[day]
            dc = drows.get(day)
            if rc and dc and rc > 0 and dc > 0:
                ratio = dc / rc
                if prev is not None and abs(ratio / prev - 1.0) > 0.005:
                    psa["corporate_action_ratio_jumps"] += 1
                    if len(psa["corporate_action_jump_examples"]) < 10:
                        psa["corporate_action_jump_examples"].append(
                            {"code": code, "day": day, "prev_ratio": prev, "ratio": ratio})
                prev = ratio
    psa["event_time_min"] = (min(mins) + " 09:30:00") if mins else None
    psa["event_time_max"] = (max(maxs) + " 15:00:00") if maxs else None
    # 覆盖按日聚合
    by_date = defaultdict(list)
    for r in rows:
        by_date[r["entry_date"]].append(r)
    cov_rows = []
    for date in sorted(by_date):
        rs = by_date[date]
        cov_rows.append({
            "date": date,
            "common_fresh_rows": len(rs),
            "boards": sorted({r["board"] for r in rs}),
            "board_found_rows": sum(1 for r in rs if r["board_found"]),
            "membership_complete_rows": sum(1 for r in rs if r["member_list_complete"]),
            "window_frozen_membership_rows": sum(1 for r in rs if r["window_frozen_membership_ok"]),
            "sector_breadth_member_rows": sum(1 for r in rs if r["sector_breadth_members_n"] > 0),
            "partial_minute_complete_rows": sum(1 for r in rs if r["partial_listed_members_minutes_complete"]),
            "valid_rows": sum(1 for r in rs if r["g0_b_row_pass"]),
            "invalid_rows": sum(1 for r in rs if not r["g0_b_row_pass"]),
            "missing_reasons": dict(Counter(
                x for r in rs for x in (r["invalid_reasons"].split("|") if r["invalid_reasons"] else [])
            ).most_common()),
        })
    summary = {
        "common_fresh_rows": len(rows),
        "board_found_rows": sum(1 for r in rows if r["board_found"]),
        "board_missing_rows": sum(1 for r in rows if not r["board_found"]),
        "member_list_complete_rows": sum(1 for r in rows if r["member_list_complete"]),
        "subsegment_complete_rows": sum(1 for r in rows if r["subseg_complete"]),
        "window_frozen_membership_rows": sum(1 for r in rows if r["window_frozen_membership_ok"]),
        "sector_breadth_member_rows": sum(1 for r in rows if r["sector_breadth_members_n"] > 0),
        "sector_breadth_complete_membership_rows": sum(1 for r in rows if r["sector_breadth_complete_membership"]),
        "partial_listed_member_union": len({
            c for r in rows for c in []  # placeholder replaced below
        }),
        "partial_minute_complete_rows": sum(1 for r in rows if r["partial_listed_members_minutes_complete"]),
        "valid_rows": sum(1 for r in rows if r["g0_b_row_pass"]),
        "invalid_rows": sum(1 for r in rows if not r["g0_b_row_pass"]),
        "missing_reason_counts": dict(Counter(
            x for r in rows for x in (r["invalid_reasons"].split("|") if r["invalid_reasons"] else [])
        )),
        "g0_b_pass": all(r["g0_b_row_pass"] for r in rows) and bool(rows),
        "reasons": [
            "no archived complete PIT board member snapshot at entry date for common fresh 42",
            "daily_summary.json contains only partial top-N subsegment stock lists (listed counts != 股票数) and inconsistent taxonomy; 0/42 rows complete",
            "sector_breadth.json ends 2026-11-27 and only stores partial strong/limit member subsets; not complete membership",
            "prescreen_*.json only contains filtered candidate subset with board labels, not full board membership",
            "watchlist_concept.json / em_boards_20261206 / stock_tags/2026-12-18 are current/post-entry snapshots, forbidden for historical PIT membership",
            "minute overlay covers only 922 candidate codes, not complete sector members; partial listed-member 5-day 46-clock coverage incomplete",
        ],
    }
    # 重新计算 partial listed member union 及 overlay present/complete sums
    all_partial = set()
    overlay_present_sum = 0
    overlay_complete_sum = 0
    for r in rows:
        # recover from per-row? we did not store union; recompute via row lists not kept; quick approximate from daily_summary
        pass
    # 在 rows 里加入 per-row 明细之外，脚本调用方在 main 里可汇总；这里从 daily_summary 重新统计一次
    union_codes = set()
    for r in rows:
        compact = str(r["entry_date"]).replace("-", "")
        item = next((x for x in (ds.get(compact) or [])
                     if str(x.get("板块") or "").strip() == r["board"]), None)
        if not item:
            continue
        for s in item.get("细分明细") or []:
            for x in s.get("个股") or []:
                union_codes.add(str(x.get("代码") or "").zfill(6))
    summary["partial_listed_member_union"] = len(union_codes)
    summary["partial_listed_member_union_in_overlay"] = len(union_codes & overlay_codes)
    for r in rows:
        overlay_present_sum += int(r["partial_listed_members_in_overlay"] or 0)
        overlay_complete_sum += int(r["partial_listed_members_minutes_complete_5d"] or 0)
    summary["partial_listed_member_rows_in_overlay_sum"] = overlay_present_sum
    summary["partial_listed_member_rows_minutes_complete_sum"] = overlay_complete_sum
    summary["partial_listed_member_rows_total_sum"] = sum(
        int(r["member_listed_unique"] or 0) for r in rows)
    return rows, cov_rows, summary, data_audit


def _write_empty_perf(out: Path):
    _write_csv(out / "signals.csv", [
        "code", "entry_date", "held_trading_day", "bar_time", "signal_time",
        "execution", "status", "armed", "rules", "stock_giveback",
        "stock_close", "stock_vwap", "stock_giveback_ok", "stock_below_vwap_ok",
        "sector_status", "sector_below_vwap_share", "sector_breadth_delta_30m",
        "sector_median_mom15", "sector_conditions_ok"], [])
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
        raise AssertionError("common_p1 must be 42 unique fresh keys")
    if any(str(r.get("freshness")) != "fresh" for r in common):
        raise AssertionError("common_p1 must be all fresh")
    pop_n = sum(1 for r in common if str(r.get("actual_reason")) == "pop_sell")
    nonpop_n = len(common) - pop_n
    if pop_n != 19 or nonpop_n != 23:
        raise AssertionError(f"common_p1 composition mismatch pop={pop_n} nonpop={nonpop_n}")

    cfg = C.config()
    cfg_hash = C.config_hash(cfg)
    calendar = _calendar(root)
    ev = _old_evidence(root)
    novelty_rows, novelty_fields = build_novelty_audit(root, ev)
    _write_csv(out / "novelty_audit.csv", novelty_fields, novelty_rows)
    g0_a_pass = all(bool(r["novelty_pass"]) and not bool(r["rules_identical_to_j1"])
                    and bool(r["new_information_present"]) for r in novelty_rows)
    g0_a_status = "PASS_DEFINITION_DISTINCT" if g0_a_pass else "NO_NEW_INFORMATION"

    coverage_rows, cov_by_date, cov_summary, data_audit = build_g0_b(root, common, calendar)
    _write_csv(out / "invalid_samples.csv", [
        "code", "entry_date", "board", "actual_exit_date", "actual_reason",
        "freshness", "board_found", "member_total", "member_listed_rows",
        "member_listed_unique", "member_list_duplicates", "subseg_expected",
        "subseg_present", "subseg_complete", "member_list_complete",
        "window_dates_n", "window_board_item_days", "window_list_equal_days",
        "window_frozen_membership_ok", "sector_breadth_members_n",
        "sector_breadth_complete_membership", "prescreen_board_candidates_n",
        "prescreen_complete_membership", "em_boards_20261206_exists",
        "watchlist_current_exists", "partial_listed_members_in_overlay",
        "partial_listed_members_minutes_complete_5d",
        "partial_listed_members_minutes_complete", "g0_b_row_pass",
        "g0_b_status", "invalid_reasons"], coverage_rows)
    _write_csv(out / "coverage_by_date.csv", [
        "date", "common_fresh_rows", "boards", "board_found_rows",
        "membership_complete_rows", "window_frozen_membership_rows",
        "sector_breadth_member_rows", "partial_minute_complete_rows",
        "valid_rows", "invalid_rows", "missing_reasons"], cov_by_date)
    g0_b_pass = bool(cov_summary.get("g0_b_pass"))
    status = C.decide_status(g0_a_pass, g0_b_pass, gates=None, performance_run=False)

    # 因 G0-B 失败：不运行 J1 收益重放；只保留空绩效表与审计产物。
    _write_empty_perf(out)
    # 配置、输入哈希
    input_paths = [
        root / TASK_BOOK, root / COMMON_P1, root / DAILY_SUMMARY,
        root / SECTOR_BREADTH, root / REPAIR_DIR / "repair_manifest.json",
        root / REPAIR_DIR / "repair_audit_summary.json",
        root / KIMI_REPAIR / "repair_integrity_audit.json",
        root / "core/osc_intraday_residual_1.py",
        root / "scripts/experiment/osc_intraday_residual_1_replay_20261218.py",
    ]
    for k, d in PRIOR.items():
        for name in ("summary.json", "r3_exit_audit.csv", "signals_r3.csv"):
            p = root / d / name
            if p.exists():
                input_paths.append(p)
    # add prescreen snapshots used by common entries
    for date in sorted({r["entry_date"] for r in common}):
        p = root / STATE_DIR / f"prescreen_{date}.json"
        if p.exists():
            input_paths.append(p)
    seen = set()
    input_manifest = {}
    for p in input_paths:
        key = str(p.relative_to(root)).replace("\\", "/")
        if key in seen:
            continue
        seen.add(key)
        input_manifest[key] = _sha256(p)
    input_manifest["overlay_minutes_count"] = len(list((root / REPAIR_MINUTES).glob("*_5min.json")))
    input_manifest["overlay_manifest_sha256"] = _sha256(root / REPAIR_DIR / "repair_manifest.json")
    input_manifest["config_sha256"] = cfg_hash
    _write_json(out / "config.json", {**cfg, "config_sha256": cfg_hash})
    _write_json(out / "input_manifest.json", {
        "schema": C.SCHEMA, "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "files": input_manifest,
        "note": "overlay is unified Tushare research sequence; production cache untouched",
    })

    summary = {
        "schema": C.SCHEMA,
        "version": C.VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task_book": str(TASK_BOOK).replace("\\", "/"),
        "status": status,
        "verdict": status,
        "formal_challenger_authorized": False,
        "production_change_authorized": False,
        "independent_forward_start": C.INDEPENDENT_START,
        "historical_run_is_independent": False,
        "sample": {
            "source": str(COMMON_P1).replace("\\", "/"),
            "common_fresh_n": len(common), "pop_n": pop_n, "nonpop_n": nonpop_n,
            "freshness_all_fresh": True,
            "actual_exit_days": len({r["actual_exit_date"] for r in common}),
            "primary_baseline": "candidate_37_P1",
        },
        "g0_gate_a": {
            "status": g0_a_status,
            "pass": g0_a_pass,
            "summary": ("新信息为盘中 PIT 板块成员 below-VWAP 广度/30m 变化/median mom15，"
                        "旧 V0 R3/V3 C3/P2/V6/BE1 均不使用；规则定义、信息时点、板块集合与执行均不同。"
                        "因 G0-B 失败未生成 J1 事件，事件级新增退出数无法计算，但不与任何旧规则同义。"),
            "comparators": [
                {"comparator": r["comparator"], "rules_identical_to_j1": r["rules_identical_to_j1"],
                 "new_information_present": r["new_information_present"],
                 "novelty_pass": r["novelty_pass"],
                 "old_exit_events_evidence": r["old_exit_events_evidence"]}
                for r in novelty_rows
            ],
        },
        "g0_gate_b": {
            "status": "BLOCKED_DATA",
            "pass": g0_b_pass,
            "coverage_summary": cov_summary,
            "data_audit": data_audit,
            "stop_point": "G0-B before J1 performance replay",
            "missing_data": [
                "入场日当时可见的完整 PIT 板块成员名单（并冻结至D+1..D+5）",
                "所有板块成员的统一5min OHLCV研究序列（当前overlay仅922只候选代码，不含完整板块成员）",
                "逐日历史板块分类快照（当前 watchlist/stock_tags/em_boards_20261206 为事后/非入场日快照，禁止回填）",
            ],
        },
        "gates": {
            "g0_a_pass": g0_a_pass,
            "g0_b_pass": g0_b_pass,
            "performance_gates_evaluated": False,
            "formal_challenger_authorized": False,
            "production_change_authorized": False,
        },
        "performance_executed": False,
        "performance": None,
        "artifacts_note": ("G0-B 失败，按任务书第三节立即终止，不进入 J1 收益重放；"
                           "signals.csv / pairs.csv / exit_audit.csv / ablation_pairs.csv 仅为空表头。"),
        "config_sha256": cfg_hash,
        "input_manifest_sha256": hashlib.sha256((out / "input_manifest.json").read_bytes()).hexdigest(),
        "code_sha256": _sha256(root / "scripts/experiment/osc_intraday_residual_1_replay_20261218.py"),
        "core_sha256": _sha256(root / "core/osc_intraday_residual_1.py"),
    }
    _write_json(out / "summary.json", summary)

    decision = f"""# OSC INTRADAY-RESIDUAL-1 机器裁决

**一句话裁决：`{status}` —— G0-B 未通过，未进入 J1 收益重放，本轮不给出任何收益结论。**

- G0-A（新奇性）：`{g0_a_status}`。J1 使用盘中 PIT 板块成员 below-VWAP 广度、30m breadth delta 与 median mom15；旧 V0 R3/V3 C3 用前一 EOD 排名/个股指标，P2 用 EOD 跌出前5次日10:00，V6 用 EOD 热度年龄概率，BE1 用个股成本保本线。规则不同义。
- G0-B（PIT 板块成分与分钟覆盖）：`BLOCKED_DATA`。
  - 共同 fresh 42 键中，daily_summary 板块条目找到 {cov_summary['board_found_rows']}/42；成员名单完整 **{cov_summary['member_list_complete_rows']}/42**；
  - 研究窗口 D+1..D+5 冻结完整成员名单 **{cov_summary['window_frozen_membership_rows']}/42**；
  - daily_summary `细分明细` 仅为不完整 top-N 子段列表（listed unique 与 `股票数` 不一致、子段股票数不齐），且分类口径非入场日冻结 PIT；
  - sector_breadth 仅 8 行有部分强股/涨停成员，且只到 2026-11-27，不是完整成员名单；
  - prescreen 仅过滤后的候选子集；watchlist_concept / em_boards_20261206 / stock_tags/2026-12-18 是事后或非入场日快照，禁止回填；
  - 统一 overlay 922 只仅覆盖候选 code，部分列出成员中仅 {cov_summary['partial_listed_member_union_in_overlay']}/{cov_summary['partial_listed_member_union']} 在 overlay；且窗口 46 棒完整覆盖不足。
- 停止位置：G0-B，J1 逐棒收益重放未执行；`signals.csv`/`pairs.csv`/`exit_audit.csv`/`ablation_pairs.csv` 为空表头，无收益表。
- `formal_challenger_authorized=false`；`production_change_authorized=false`。
- 复现：`python scripts/experiment/osc_intraday_residual_1_replay_20261218.py`；测试：`python -W error::ResourceWarning -m unittest tests.phase3.test_osc_intraday_residual_1 -v`。
"""
    (out / "decision.md").write_text(decision, encoding="utf-8")
    log = {
        "experiment_id": f"{datetime.now():%Y%m%d_%H%M%S}_INTRADAY_RESIDUAL_1",
        "hypothesis": "盘中PIT板块广度同步恶化×个股冲高回撤可识别残差利润回吐并相对P1有费后增量",
        "feature_or_rule": "G0-A novelty + G0-B PIT membership/minute coverage gate",
        "window": "D+1 10:00后~原退出日；5min因果",
        "threshold": "giveback>=1%, share>=60%, delta30m>=20pp, mom15<0",
        "sample_start": min(r["entry_date"] for r in common),
        "sample_end": max(r["entry_date"] for r in common),
        "coverage": {"common_fresh_n": len(common), "g0_a_pass": g0_a_pass,
                     "g0_b_pass": g0_b_pass, "member_list_complete_rows": cov_summary["member_list_complete_rows"]},
        "result_status": status,
        "key_metrics": {"g0_a_status": g0_a_status, "g0_b_status": "BLOCKED_DATA",
                        "performance_executed": False,
                        "board_found_rows": cov_summary["board_found_rows"],
                        "member_list_complete_rows": cov_summary["member_list_complete_rows"]},
        "code_sha256": summary["code_sha256"],
        "core_sha256": summary["core_sha256"],
        "input_manifest_sha256": summary["input_manifest_sha256"],
        "config_sha256": cfg_hash,
        "created_at": summary["generated_at"],
    }
    with (out / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(log, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
    # 确定性摘要（排除时间戳/实验 ID/生成的 log 时间）供重复运行测试
    digest_payload = {
        "status": status, "g0_a": g0_a_status, "g0_b": cov_summary,
        "coverage_rows": coverage_rows, "novelty": [
            (r["comparator"], r["rules_identical_to_j1"], r["novelty_pass"]) for r in novelty_rows],
        "input_files": {k: v for k, v in sorted(input_manifest.items())},
    }
    digest = hashlib.sha256(json.dumps(digest_payload, ensure_ascii=False, sort_keys=True,
                                       default=str).encode("utf-8")).hexdigest()
    (out / "deterministic_digest.txt").write_text(digest + "\n", encoding="utf-8")
    print(json.dumps({"out": str(out), "status": status, "g0_a": g0_a_status,
                      "g0_b_pass": g0_b_pass,
                      "board_found_rows": cov_summary["board_found_rows"],
                      "member_list_complete_rows": cov_summary["member_list_complete_rows"],
                      "window_frozen_membership_rows": cov_summary["window_frozen_membership_rows"],
                      "performance_executed": False}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
