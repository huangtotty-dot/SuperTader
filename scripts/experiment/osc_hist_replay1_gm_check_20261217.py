# -*- coding: utf-8 -*-
"""OSC HIST-REPLAY-1 Step5：对固定抽样合格日核对 GM 工程回测产物。

抽样规则：合格日按日期排序，取最早、居中、最晚各 1 日（不足 3 日全部）。
只核对实现（完整池输入、排序、成交、退出、权益差异归因），不替代全样本历史结果。
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.experiment import gap_pit1_gm_crosscheck_20261217 as X  # noqa: E402
from core import osc_hist_replay1 as H  # noqa: E402


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _read_csv(path: Path):
    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _events(path: Path):
    out = []
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except Exception:
                continue
    except Exception:
        pass
    return out


def _gm_meta(run_dir: Path):
    return {
        "dir": str(run_dir),
        "config": _load_json(run_dir / "config.json"),
        "summary": _load_json(run_dir / "summary.json"),
        "intentions": _read_csv(run_dir / "intentions.csv"),
        "orders": _read_csv(run_dir / "orders.csv"),
        "fills": _read_csv(run_dir / "fills.csv"),
        "equity": _read_csv(run_dir / "equity_daily.csv"),
        "events": _events(run_dir / "events.jsonl"),
    }


def _local_arm(run_dir: Path, date: str, arm: str):
    trades = [r for r in _read_csv(run_dir / "trades.csv")
              if r.get("entry_date") == date and r.get("arm") == arm]
    entries = []
    audits = []
    for r in trades:
        qty = int(float(r.get("qty") or 0)) if r.get("qty") not in ("", "NA", None) else 0
        entries.append({
            "code": r.get("code"), "qty": qty, "entry_price": X._num(r.get("entry_price")),
            "entry_fee": X._num(r.get("entry_fee")), "buy_notional": X._num(r.get("buy_notional")),
            "entry_status": r.get("entry_status"), "gap": X._num(r.get("gap")),
            "selection_rank": X._num(r.get("rank")),
        })
        if r.get("round_trip_status") == "closed_data_complete":
            audits.append({
                "code": r.get("code"), "qty": qty,
                "exit_date": r.get("exit_date") or None,
                "exit_reason": r.get("exit_reason") or None,
                "exit_price": X._num(r.get("exit_price")),
                "sell_fee": X._num(r.get("sell_fee")),
                "sell_notional": X._num(r.get("sell_notional")),
            })
    equity = []
    for e in _read_csv(run_dir / "cohort_daily_equity.csv"):
        if e.get("entry_date") == date and e.get("arm") == arm:
            equity.append({
                "date": e.get("date"), "status": e.get("status"),
                "cash": X._num(e.get("cash")), "market_value": X._num(e.get("market_value")),
                "total_equity": X._num(e.get("total_equity")),
                "reasons": e.get("reasons") or "",
            })
    return {"entries": entries, "filled": [e for e in entries if e.get("entry_status") == "filled" and e["qty"] > 0],
            "audits": audits, "equity": equity, "daily_by_code": {},
            "as_of": f"{date} 23:59:59"}


def _input_mismatch_codes(run_dir: Path, date: str, gm_events):
    pool = _read_csv(run_dir / "qualified_pool" / f"{date}.csv")
    local = {str(r["code"]): X._num(r.get("entry_price")) for r in pool}
    gm_bars = {}
    for ev in gm_events:
        if ev.get("event") == "native_entry_bar":
            code = str(ev.get("code"))
            bar = ev.get("bar") or {}
            if code:
                gm_bars[code] = bar
    mismatches = []
    details = {}
    for code, ref_price in local.items():
        bar = gm_bars.get(code)
        gclose = X._num((bar or {}).get("close"))
        eob = str((bar or {}).get("eob") or "")
        ok = (bar is not None and ref_price is not None and gclose is not None
              and abs(gclose - ref_price) <= max(0.01, abs(ref_price) * 1e-4)
              and eob == f"{date} 10:00:00")
        if not ok:
            mismatches.append(code)
        details[code] = {"local_entry_price": ref_price, "gm_close": gclose, "gm_eob": eob,
                         "match": ok}
    return sorted(set(mismatches)), details


def _overall_status(compared_dates, arms_all, unexplained, explained_false, sample_dates):
    if not compared_dates:
        return "not_run"
    complete_runs = sum(1 for _, _, a in arms_all if a.get("gm_equity_closed"))
    noncomplete = len(arms_all) - complete_runs
    if noncomplete or unexplained or explained_false or len(arms_all) != 2 * len(sample_dates):
        return "partial_or_blocked"
    return "compared"


def _summarize_arm_rows(sel, fill, exit_rows, eq):
    """P0-3：explained=false / 非可归因分类也必须进入未解释计数。"""
    unattributable = {"selection_mismatch", "quantity_mismatch",
                      "exit_semantics_mismatch", "unexplained"}
    diff_counts = {}
    unexplained_rows = []
    explained_false_count = 0
    for table, rows in (("selection", sel), ("fill", fill),
                        ("exit", exit_rows), ("equity", eq)):
        for r in rows or []:
            cls = str(r.get("diff_class") or "match")
            if cls != "match":
                for part in cls.split("|"):
                    diff_counts[part] = diff_counts.get(part, 0) + 1
            explained = r.get("explained")
            if explained is False:
                explained_false_count += 1
            classes = set(cls.split("|"))
            # P2：组合分类中出现 selection/quantity/exit_semantics/unexplained
            # 时，即使上游误写 explained=true 也必须进入未归因计数。
            if ("unexplained" in classes or explained is False
                    or bool(classes & unattributable)):
                unexplained_rows.append({"table": table, "code": r.get("code"),
                                         "diff_class": cls, "explained": explained,
                                         "note": r.get("note") or ""})
    # 去重按 table+code+diff_class（同一行不在多表重复通常）
    unique = {(x["table"], x["code"], x["diff_class"], x["note"]): x for x in unexplained_rows}
    unexplained_rows = list(unique.values())
    return {"diff_counts": diff_counts, "explained_false_count": explained_false_count,
            "unexplained_count": len(unexplained_rows),
            "unexplained_rows": unexplained_rows}


def _compare_date(run_dir: Path, gm_root: Path, date: str):
    result = {"date": date, "arms": {}, "unexplained_count": 0, "status": "compared"}
    for arm in ("gap_ascending", "gap_descending"):
        compact = date.replace("-", "")
        suffix = 'asc' if arm == 'gap_ascending' else 'desc'
        gdir = gm_root / f"hist_sample_{compact}_{suffix}"
        gm = _gm_meta(gdir)
        if not gm["summary"]:
            alt = gm_root / f"hist_sample_{compact}_{suffix}_v2"
            alt_meta = _gm_meta(alt)
            if alt_meta["summary"]:
                gdir, gm = alt, alt_meta
        if not gm["summary"]:
            result["arms"][arm] = {"status": "blocked_gm_sample_missing",
                                   "dir": str(gdir)}
            result["status"] = "partial_or_blocked"
            continue
        local_arm = _local_arm(run_dir, date, arm)
        mismatch, input_details = _input_mismatch_codes(run_dir, date, gm["events"])
        # 本地研究意图行（从 HIST entries 构造 comparator 形状）
        local_intents = [{
            "code": e["code"], "rank": e.get("selection_rank"), "reference_qty": e.get("qty"),
            "gap": e.get("gap"),
        } for e in local_arm["entries"]]
        sel = X._classify_selection(local_intents, gm["intentions"], set(mismatch))
        fill = X._classify_fills(arm, local_arm, gm, set(mismatch))
        exit_rows = X._classify_exits(arm, local_arm, gm, set(mismatch))
        # GM equity CSV 已有字段；local daily_by_code 为空会在非空持仓日分类 eod_difference
        eq = X._classify_equity(arm, local_arm, gm, set(mismatch))
        summ = _summarize_arm_rows(sel, fill, exit_rows, eq)
        gm_summary = gm["summary"] or {}
        gm_status = gm_summary.get("status")
        gm_counts = gm_summary.get("counts") or {}
        gm_equity_closed = bool(
            str(gm_status) in ("completed_engineering_only", "completed_research_crosscheck")
            and int(gm_counts.get("positions_open") or 0) == 0
            and all(str(r.get("status")) == "complete" for r in gm["equity"])
        )
        result["unexplained_count"] += int(summ["unexplained_count"])
        result["explained_false_count"] = result.get("explained_false_count", 0) + int(summ["explained_false_count"])
        result["arms"][arm] = {
            "status": "compared",
            "gm_status": gm_status,
            "gm_equity_closed": gm_equity_closed,
            "gm_counts": gm_counts,
            "gm_dir": str(gdir),
            "input_bar_check": {"mismatches": mismatch, "details": input_details},
            "selection_diff": sel,
            "fill_diff": fill,
            "exit_diff": exit_rows,
            "equity_diff": eq,
            "diff_counts": summ["diff_counts"],
            "explained_false_count": summ["explained_false_count"],
            "unexplained_count": summ["unexplained_count"],
            "unexplained_rows": summ["unexplained_rows"],
        }
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--gm-root", default=str(ROOT / "t_io" / "validation" / "gap_pit1_gm_crosscheck_20261217"))
    args = ap.parse_args()
    run_dir = Path(args.run_dir).resolve()
    gm_root = Path(args.gm_root).resolve()
    audit = _read_csv(run_dir / "daily_data_audit.csv")
    eligible = sorted([r["date"] for r in audit if r.get("status") == "eligible"])
    sample_dates = []
    if eligible:
        sample_dates = sorted({eligible[0], eligible[len(eligible) // 2], eligible[-1]})
    results = [_compare_date(run_dir, gm_root, d) for d in sample_dates]
    unexplained = sum(int((a or {}).get("unexplained_count") or 0)
                      for r in results for a in (r.get("arms") or {}).values())
    explained_false = sum(int((a or {}).get("explained_false_count") or 0)
                          for r in results for a in (r.get("arms") or {}).values())
    compared_dates = [r["date"] for r in results if r.get("status") == "compared"]
    arms_all = [(r["date"], arm, a) for r in results for arm, a in (r.get("arms") or {}).items()
                if a.get("status") == "compared"]
    gm_status_counts = {}
    for _, _, a in arms_all:
        st = str(a.get("gm_status") or "missing")
        gm_status_counts[st] = gm_status_counts.get(st, 0) + 1
    complete_runs = sum(1 for _, _, a in arms_all if a.get("gm_equity_closed"))
    noncomplete_runs = len(arms_all) - complete_runs
    overall = _overall_status(compared_dates, arms_all, unexplained,
                              explained_false, sample_dates)
    unexplained_rows = []
    for r in results:
        for arm, a in (r.get("arms") or {}).items():
            for row in (a.get("unexplained_rows") or []):
                unexplained_rows.append({"date": r["date"], "arm": arm, **row})
    summary = {
        "schema": "osc-hist-replay1-gm-crosscheck.v1",
        "rule": "eligible dates sorted -> earliest / middle / latest",
        "eligible_dates": eligible,
        "sample_dates": sample_dates,
        "compared_dates": compared_dates,
        "status": overall,
        "unexplained_count": unexplained,
        "explained_false_count": explained_false,
        "unexplained_rows": unexplained_rows,
        "gm_status_counts": gm_status_counts,
        "gm_runs_total": len(arms_all),
        "gm_runs_complete": complete_runs,
        "gm_runs_noncomplete": noncomplete_runs,
        "gm_equity_closed_runs": complete_runs,
        "gm_root": str(gm_root),
        "results": results,
        "boundary": "抽样仅验证实现与执行语义；任一抽样 GM 非 complete 或存在 explained=false/unexplained 时只会是 partial_or_blocked，不替代全样本历史结果，不构成生产放行。",
    }
    (run_dir / "gm_crosscheck_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8")
    summary_path = run_dir / "summary.json"
    main_summary = _load_json(summary_path)
    if main_summary:
        main_summary["gm_crosscheck"] = {
            "status": summary["status"], "sample_dates": sample_dates,
            "compared_dates": compared_dates, "unexplained_count": unexplained,
            "explained_false_count": explained_false,
            "gm_status_counts": gm_status_counts,
            "gm_runs_complete": complete_runs,
            "gm_runs_noncomplete": noncomplete_runs,
            "summary_file": "gm_crosscheck_summary.json",
        }
        # P0：GM Step5 完成后用真实 GM/公司行动/价格源状态重算 verdict/status
        metrics_path = run_dir / "metrics.json"
        metrics = _load_json(metrics_path)
        if metrics:
            verdict = H.decide_verdict(
                metrics, audit_problems=None, implementation_problems=None,
                gm_unexplained=unexplained, sensitivity=main_summary.get("sensitivity"),
                gm_crosscheck=summary,
                corporate_action=main_summary.get("corporate_action"),
                price_source_review=main_summary.get("price_source_review"))
            main_summary["verdict"] = verdict
            main_summary["status"] = verdict["verdict"]
            summary["recomputed_verdict"] = verdict
            (run_dir / "gm_crosscheck_summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True,
                           allow_nan=False) + "\n", encoding="utf-8")
        summary_path.write_text(json.dumps(main_summary, ensure_ascii=False, indent=2,
                                          sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"sample_dates": sample_dates, "compared_dates": compared_dates,
                      "unexplained_count": unexplained}, ensure_ascii=False))


if __name__ == "__main__":
    main()
