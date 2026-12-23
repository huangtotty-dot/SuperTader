# -*- coding: utf-8 -*-
"""GAP-PIT-1 两臂闭合数据与逐日权益 readiness；不计算绩效、不联网、不下单。

用法：
    python scripts/experiment/gap_pit1_close_readiness_20261217.py
    python scripts/experiment/gap_pit1_close_readiness_20261217.py \
        --dates 2026-12-15 2026-12-17 --as-of "2026-12-17 23:59:59"

只有先通过入场 G.audit_day 的日期才构造同一合格池两臂。开放删失不是零收益，
历史缺数不是开放样本；本脚本永远不输出排序收益、MDD 或生产晋级结论。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import math
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "execution" / "auto",
             ROOT / "execution" / "auto" / "_gm" / "gm_bridge"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import osc_gap_pit1 as G  # noqa: E402
from core import osc_gap_pit1_close as C  # noqa: E402

_SPEC = importlib.util.spec_from_file_location(
    "gap_range_ordering_w50", ROOT / "scripts" / "experiment" / "gap_range_ordering_w50.py")
w50 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(w50)

DEFAULT_OUT = ROOT / "t_io" / "validation" / "gap_pit1_close_readiness_20261217"
ARMS = ("gap_ascending", "gap_descending")


class Inputs:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.records = {}

    def json(self, path: Path):
        path = path.resolve()
        key = (str(path.relative_to(self.root)).replace("\\", "/")
               if path.is_relative_to(self.root) else str(path))
        if not path.exists():
            self.records[key] = {"exists": False}
            return {}
        raw = path.read_bytes()
        self.records[key] = {"exists": True, "bytes": len(raw),
                             "sha256": hashlib.sha256(raw).hexdigest()}
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
            if isinstance(payload, dict):
                for field in ("saved_at", "captured_at", "eod_verified_at"):
                    if payload.get(field) is not None:
                        self.records[key][field] = payload[field]
            return payload
        except Exception as exc:
            self.records[key]["read_error"] = type(exc).__name__
            return {}

    def source(self, path: Path):
        self.json(path)
        resolved = path.resolve()
        key = (str(resolved.relative_to(self.root)).replace("\\", "/")
               if resolved.is_relative_to(self.root) else str(resolved))
        self.records[key].pop("read_error", None)

    def sorted(self):
        return [{"path": key, **self.records[key]} for key in sorted(self.records)]


def write_json(path: Path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def write_csv(path: Path, fields: list[str], rows: list[dict]):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: ("NA" if row.get(field) is None else row.get(field, "NA"))
                             for field in fields})


def _valid_cash(report: dict):
    summary = (report or {}).get("summary") or {}
    try:
        cash = float(summary.get("cash_available"))
    except (TypeError, ValueError, OverflowError):
        return None, ["exec_report_cash_available_missing_or_invalid"]
    problems = []
    if not math.isfinite(cash) or cash < 0:
        problems.append("exec_report_cash_available_missing_or_invalid")
    if summary.get("cash_read_ok") is not True:
        problems.append("exec_report_cash_read_not_ok")
    return (cash if not problems else None), problems


def _pool(snapshot: dict, replay: dict, temp) -> list[dict]:
    rows = []
    candidates = snapshot.get("candidates") or {}
    bars = snapshot.get("bars") or {}
    for code in replay.get("qualified_codes") or []:
        rec = candidates[code]
        entry_bar = bars[code]
        prev_close, ma20 = float(rec["prev_close"]), float(rec["ma20"])
        rows.append({
            "code": code, "entry_date": str(snapshot["date"]),
            "gap": w50.gap_at_1000(entry_bar["close"], prev_close),
            "entry_price": float(entry_bar["close"]), "entry_bar": dict(entry_bar),
            "prev_close": prev_close, "ma20": ma20,
            "dev20": prev_close / ma20 - 1.0, "board": rec.get("board") or "",
            "temp": temp,
        })
    return rows


def _base_day(audit: dict) -> dict:
    return {
        "date": audit["date"], "sample_role": audit["sample_role"],
        "independent_sample_eligible": audit["independent_sample_eligible"],
        "entry_status": audit["status"], "entry_snapshot_ready": audit["entry_snapshot_ready"],
        "candidate_n": audit["coverage"]["expected_count"],
        "qualified_n": audit["decision_replay"].get("qualified_n"),
        "entry_reasons": list(audit["reasons"]), "close_status": audit["status"],
        "close_reasons": [], "arms": {}, "selected_entries": 0, "filled_entries": 0,
        "closed_round_trips_constructed": 0, "open_censored_trades": 0,
        "not_run_trades": 0, "performance_comparison": "not_run/readiness_only",
    }


def _minute_file_for(minute_dir: Path, code: str, date: str) -> Path:
    """多日期研究分钟布局：<minute_dir>/<date>/<code>.<SH|SZ>_5min.json。

    兼容旧单日期平铺 <minute_dir>/<code>.<suffix>_5min.json（历史研究 run）。
    """
    suffix = "SH" if str(code).startswith(("5", "6", "9")) else "SZ"
    fname = f"{code}.{suffix}_5min.json"
    dated = Path(minute_dir) / str(date) / fname
    if dated.exists():
        return dated
    flat = Path(minute_dir) / fname
    if flat.exists():
        return flat
    return dated


def _minute_input_meta(root: Path, minute_dir: Path, inputs: Inputs | None = None) -> dict:
    """记录分钟输入来源/口径/抓取时间/哈希；回放/修复必须显式可追溯、禁止混源。"""
    default_dir = (root / "t_io" / "cache" / "tushare_mins").resolve()
    md = Path(minute_dir).resolve()
    is_natural = md == default_dir
    manifest_fp = md / "manifest.json"
    man = {}
    if manifest_fp.exists():
        if inputs is not None:
            inputs.source(manifest_fp)
        try:
            loaded = json.loads(manifest_fp.read_text(encoding="utf-8"))
            man = loaded if isinstance(loaded, dict) else {}
        except Exception:
            man = {}
    if inputs is not None and not is_natural:
        for fp in sorted(md.rglob("*_5min.json")):
            if fp.is_file():
                inputs.source(fp)
    meta = {
        "input_mode": "natural_or_repaired",
        "minute_dir": str(md),
        "minute_dir_kind": "natural_production_cache" if is_natural else "repaired_research_dir",
        "source": man.get("source") if man else (
            "production_tushare_mins_cache" if is_natural else None),
        "adjust": man.get("adjust") if man else (
            "natural_cache_unknown" if is_natural else None),
        "fetch_range": man.get("fetch_range") if man else None,
        "fetched_at": man.get("fetched_at") if man else None,
        "availability_mode": man.get("availability_mode") if man else (
            "natural" if is_natural else "unknown"),
        "manifest_path": str(manifest_fp) if manifest_fp.exists() else None,
        "manifest_sha256": (hashlib.sha256(manifest_fp.read_bytes()).hexdigest()
                            if manifest_fp.exists() else None),
        "mixed_source_allowed": False,
    }
    return meta


def run(root: Path, out: Path, dates: list[str], as_of: str,
        minute_dir: Path | None = None, minute_meta: dict | None = None):
    root = Path(root).resolve()
    out = Path(out).resolve()
    inputs = Inputs(root)
    state = root / "t_io" / "state" / "weak_strong_book"
    samples = root / "t_io" / "validation" / "gate_samples"
    default_minutes = root / "t_io" / "cache" / "tushare_mins"
    minute_dir = Path(minute_dir).resolve() if minute_dir else default_minutes
    if minute_meta is None:
        minute_meta = _minute_input_meta(root, minute_dir, inputs)
    else:
        minute_meta = dict(minute_meta)
        minute_meta.setdefault("input_mode", "natural_or_repaired")
    calendar_payload = inputs.json(root / "t_io" / "cache" / "daily_kline" / "index_sh000001.json")
    trading_days = sorted({str(row.get("date"))[:10] for row in (calendar_payload.get("rows") or [])
                           if isinstance(row, dict) and row.get("date")})
    cutoff = datetime.fromisoformat(as_of)
    trading_days = [day for day in trading_days if day <= cutoff.date().isoformat()]
    results, trade_rows, equity_rows = [], [], []
    daily_dir = root / "t_io" / "cache" / "daily_kline"

    for date in dates:
        snapshot = inputs.json(samples / f"{date}.json")
        decision = inputs.json(state / f"decision_{date}.json")
        prescreen = inputs.json(state / f"prescreen_{date}.json")
        day_state = inputs.json(state / f"day_state_{date}.json")
        report = inputs.json(state / f"exec_report_{date}.json")
        audit = G.audit_day(snapshot, decision, prescreen, day_state, date)
        day = _base_day(audit)
        results.append(day)
        if not audit["entry_snapshot_ready"]:
            day["close_reasons"] = ["entry_readiness_not_passed"]
            continue

        params = snapshot.get("execution_params") or {}
        required_params = ("top_n", "single_budget", "daily_budget", "cash_headroom", "temp")
        missing = [key for key in required_params if key not in params]
        starting_cash, cash_problems = _valid_cash(report)
        problems = ["missing_historical_execution_params:" + key for key in missing] + cash_problems
        if not trading_days or date not in trading_days:
            problems.append("entry_date_missing_from_index_trading_calendar")
        if problems:
            day.update(close_status="not_run/insufficient_data", close_reasons=problems)
            continue

        pool = _pool(snapshot, audit["decision_replay"], params["temp"])
        selected = w50.select_arms(pool, top_n=int(params["top_n"]))
        for arm in ARMS:
            entries, _ = w50.allocate_entries(
                selected[arm], starting_cash,
                single_budget=params["single_budget"], daily_budget=params["daily_budget"],
                cash_headroom=params["cash_headroom"])
            filled = [row for row in entries if row.get("entry_status") == "filled"
                      and int(row.get("qty") or 0) > 0]
            day["selected_entries"] += len(entries)
            day["filled_entries"] += len(filled)
            arm_summary = {"selected_entries": len(entries), "filled_entries": len(filled),
                           "closed_round_trips_constructed": 0, "open_censored_trades": 0,
                           "not_run_trades": 0, "status": "not_applicable/no_filled_entry"}
            day["arms"][arm] = arm_summary
            for row in entries:
                if row.get("entry_status") != "filled" or int(row.get("qty") or 0) <= 0:
                    trade_rows.append({
                        "entry_date": date, "arm": arm, "code": row["code"],
                        "selection_rank": row.get("selection_rank"), "gap": row.get("gap"),
                        "entry_status": row.get("entry_status"), "qty": row.get("qty", 0),
                        "entry_price": row.get("entry_price"), "temp": row.get("temp"),
                        "dev20": row.get("dev20"), "round_trip_status": "not_applicable/no_fill",
                        "exit_date": None, "exit_reason": None, "exit_price": None,
                        "net_pnl": None, "net_return_pct": None,
                        "performance_status": "not_run/readiness_only", "reasons": [],
                    })
            audits = []
            for row in filled:
                code = row["code"]
                minute = inputs.json(_minute_file_for(minute_dir, code, date))
                daily = inputs.json(daily_dir / f"{code}.json")
                result = C.audit_trade(row, minute, daily, trading_days, cutoff)
                audits.append(result)
                status = result["round_trip_status"]
                if status == "closed_data_complete":
                    day["closed_round_trips_constructed"] += 1
                    arm_summary["closed_round_trips_constructed"] += 1
                elif status == "open_censored":
                    day["open_censored_trades"] += 1
                    arm_summary["open_censored_trades"] += 1
                else:
                    day["not_run_trades"] += 1
                    arm_summary["not_run_trades"] += 1
                trade_rows.append({
                    "entry_date": date, "arm": arm, "code": code,
                    "selection_rank": row.get("selection_rank"), "gap": row.get("gap"),
                    "entry_status": row.get("entry_status"), "qty": row.get("qty"),
                    "entry_price": row.get("entry_price"), "buy_notional": row.get("buy_notional"),
                    "entry_fee": row.get("entry_fee"), "temp": row.get("temp"),
                    "dev20": row.get("dev20"), "round_trip_status": status,
                    "exit_date": result.get("exit_date"), "exit_reason": result.get("exit_reason"),
                    "exit_price": result.get("exit_price"), "sell_notional": result.get("sell_notional"),
                    "sell_fee": result.get("sell_fee"), "cash_proceeds": result.get("cash_proceeds"),
                    "net_pnl": None, "net_return_pct": None,
                    "performance_status": "not_run/readiness_only",
                    "observation_count": len(result.get("observations") or []),
                    "reasons": result.get("reasons") or [],
                })
            if filled:
                statuses = {row["round_trip_status"] for row in audits}
                arm_summary["status"] = (
                    "not_run/insufficient_data" if "not_run/insufficient_data" in statuses
                    else "open_censored" if "open_censored" in statuses
                    else "closed_data_complete")
                for equity in C.build_daily_equity(date, starting_cash, filled, audits,
                                                   trading_days, cutoff):
                    equity_rows.append({"entry_date": date, "arm": arm, **equity,
                                        "performance_status": "not_run/readiness_only"})
        if day["not_run_trades"]:
            day["close_status"] = "not_run/insufficient_data"
        elif day["open_censored_trades"]:
            day["close_status"] = "open_censored"
        elif day["filled_entries"]:
            day["close_status"] = "closed_data_complete"
        else:
            day["close_status"] = "not_applicable/no_filled_entry"

    for source in (ROOT / "core" / "osc_gap_pit1.py", ROOT / "core" / "osc_gap_pit1_close.py",
                   Path(__file__).resolve(), ROOT / "scripts" / "experiment" / "gap_range_ordering_w50.py",
                   ROOT / "execution" / "auto" / "oversold_gap_confirm" / "decision.py",
                   ROOT / "execution" / "auto" / "oversold_gap_confirm" / "hooks.py"):
        inputs.source(source)

    ready = [row for row in results if row["entry_snapshot_ready"]]
    summary = {
        "schema": C.SCHEMA, "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of": cutoff.isoformat(sep=" "), "readiness_only": True,
        "input_mode": minute_meta.get("input_mode", "natural_or_repaired"),
        "minute_input": minute_meta,
        "production_change_authorized": False, "production_ordering": "gap_descending_unchanged",
        "performance_comparison": {
            "status": "not_run/readiness_only", "gap_ascending_minus_descending": None,
            "mdd": None, "reason": "只审计闭合数据与会计权益，不计算或比较两臂绩效"},
        "sample": {
            "dates": dates, "days": len(results), "entry_snapshot_ready_days": len(ready),
            "independent_entry_start": G.INDEPENDENT_ENTRY_START,
            "independent_entry_ready_days": sum(row["independent_sample_eligible"] for row in results),
            "selected_entries": sum(row["selected_entries"] for row in results),
            "filled_entries": sum(row["filled_entries"] for row in results),
            "closed_round_trips_constructed": sum(row["closed_round_trips_constructed"] for row in results),
            "open_censored_trades": sum(row["open_censored_trades"] for row in results),
            "not_run_trades": sum(row["not_run_trades"] for row in results),
            "daily_equity_rows": len(equity_rows),
            "daily_equity_complete_rows": sum(row["status"] == "complete" for row in equity_rows),
            "daily_equity_open_rows": sum(row["status"] == "open_censored" for row in equity_rows),
            "daily_equity_not_run_rows": sum(row["status"] == "not_run/insufficient_data" for row in equity_rows),
        },
        "rules": {
            "e1_times": list(C.E1_CLOCKS), "full_day_required_bars": len(C.DAY_CLOCKS),
            "full_day_last_bar": "14:50", "eod": "verified daily close at/after 15:00",
            "equity": "cash + sum(qty * verified_eod_close)",
            "open_censored": "必要时点尚未到 as_of；收益与净值相关结论保持 null",
            "insufficient_data": "必要时点已过但输入缺失、非法、重复或 saved_at 不合格",
            "fee_sell": float(C.FEE_SELL), "fee_buy": float(w50.FEE_BUY),
        },
        "days": results, "input_manifest": inputs.sorted(),
    }
    out.mkdir(parents=True, exist_ok=True)
    summary["input_manifest_files"] = inputs.sorted()
    _minute_files = [x for x in summary["input_manifest_files"]
                     if x.get("exists") and str(x.get("path", "")).endswith("_5min.json")]
    _repaired_n = (len(_minute_files)
                   if minute_meta.get("minute_dir_kind") == "repaired_research_dir" else 0)
    summary["repaired_minute_files"] = _repaired_n
    summary["sample"]["repaired_minute_files"] = _repaired_n
    write_json(out / "summary.json", summary)
    write_json(out / "input_manifest.json", {
        "schema": C.SCHEMA,
        "generated_at": summary["generated_at"],
        "input_mode": minute_meta.get("input_mode", "natural_or_repaired"),
        "minute_input": minute_meta,
        "files": inputs.sorted(),
    })
    write_csv(out / "days.csv", [
        "date", "sample_role", "entry_snapshot_ready", "candidate_n", "qualified_n",
        "entry_status", "close_status", "selected_entries", "filled_entries",
        "closed_round_trips_constructed", "open_censored_trades", "not_run_trades",
        "independent_sample_eligible", "entry_reasons", "close_reasons",
        "performance_comparison"], results)
    write_csv(out / "trades.csv", [
        "entry_date", "arm", "code", "selection_rank", "gap", "entry_status", "qty",
        "entry_price", "buy_notional", "entry_fee", "temp", "dev20", "round_trip_status",
        "exit_date", "exit_reason", "exit_price", "sell_notional", "sell_fee", "cash_proceeds",
        "net_pnl", "net_return_pct", "performance_status", "observation_count", "reasons"], trade_rows)
    write_csv(out / "daily_equity.csv", [
        "entry_date", "arm", "date", "status", "cash", "market_value", "total_equity",
        "open_positions", "performance_status", "reasons"], equity_rows)

    lines = [
        "# GAP-PIT-1 闭合数据链与组合权益 readiness", "",
        "> 只审计退出观察、开放删失和会计曲线；不计算 gap 两臂收益或 MDD，不授权生产变更。", "",
        f"- 审计时点：`{cutoff.isoformat(sep=' ')}`；扫描 {len(results)} 日，入场通过 {len(ready)} 日。",
        f"- 独立样本起点：{G.INDEPENDENT_ENTRY_START}；独立入场通过 {summary['sample']['independent_entry_ready_days']} 日。",
        f"- 构造闭合往返：{summary['sample']['closed_round_trips_constructed']} 笔；开放：{summary['sample']['open_censored_trades']} 笔；历史缺数：{summary['sample']['not_run_trades']} 笔。",
        "- 生产排序继续保持 gap 降序；这里的闭合数据齐全不代表策略有效或可上线。", "",
        "| 日期 | 入场闸门 | 闭合状态 | 构造入场 | 闭合 | 开放 | 缺数 |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for row in results:
        lines.append("| {date} | {entry} | {close} | {filled} | {closed} | {opened} | {not_run} |".format(
            date=row["date"], entry="通过" if row["entry_snapshot_ready"] else "未通过",
            close=row["close_status"], filled=row["filled_entries"],
            closed=row["closed_round_trips_constructed"], opened=row["open_censored_trades"],
            not_run=row["not_run_trades"]))
    lines += ["", "## 数据边界", "",
              "- D+1 E1 仅聚合 09:35～10:00 六根 5 分钟棒；触发看 E1 high，成交代理为同一 E1 close。",
              "- 未 pop 才要求当日完整 46 根棒与 14:50 close；14:50 先到期、后止损，T+1 优先。",
              "- 必要时点尚未到 as_of 为 `open_censored`；时点已过但缺数或非法为 `not_run/insufficient_data`。",
              "- 退出后现金按卖出名义金额减费用回款；仍持仓必须逐只具备已验证 EOD close。",
              "- 任一持仓价格或状态未知，当日 `total_equity=NA`；不得用现金变化代替组合损益。", "",
              "## 未通过／未闭合原因", ""]
    for row in results:
        reasons = list(row["entry_reasons"] if not row["entry_snapshot_ready"] else row["close_reasons"])
        if reasons:
            lines.append(f"- {row['date']}：`{'；'.join(reasons)}`。")
    if not any((row["entry_reasons"] if not row["entry_snapshot_ready"] else row["close_reasons"])
               for row in results):
        lines.append("- 无整日级阻断原因；逐笔状态见 `trades.csv`。")
    (out / "decision.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=None,
                        help="输出目录；默认自然基线目录。修复输入必须显式传独立 --out")
    parser.add_argument("--dates", nargs="*", default=None)
    parser.add_argument("--as-of", default=datetime.now().isoformat(timespec="seconds"))
    parser.add_argument("--minute-dir", type=Path, default=None,
                        help="5min 输入目录；默认 t_io/cache/tushare_mins")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    default_minutes = (root / "t_io" / "cache" / "tushare_mins").resolve()
    minute_dir = args.minute_dir.resolve() if args.minute_dir else default_minutes
    repaired = minute_dir != default_minutes
    out = args.out.resolve() if args.out else DEFAULT_OUT.resolve()
    if repaired:
        if args.out is None:
            raise SystemExit("使用独立 --minute-dir 进行回溯/修复运行时必须同时显式指定独立 --out（禁止写自然基线）")
        if out == DEFAULT_OUT.resolve():
            raise SystemExit("修复/回溯运行的 --out 不得覆盖自然基线目录")
    if out == default_minutes or out.is_relative_to(default_minutes):
        raise SystemExit("--out 不得写入生产分钟缓存目录 t_io/cache/tushare_mins")
    dates = args.dates
    if not dates:
        sample_dir = root / "t_io" / "validation" / "gate_samples"
        dates = sorted(path.stem for path in sample_dir.glob("*.json"))
    if not dates:
        raise SystemExit("没有 gate_samples；请等待生产快照或用 --dates 指定日期")
    summary = run(root, out, dates, args.as_of, minute_dir=minute_dir)
    print(json.dumps({"out": str(out), "sample": summary["sample"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
