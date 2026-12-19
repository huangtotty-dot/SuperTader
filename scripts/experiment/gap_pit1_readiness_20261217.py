# -*- coding: utf-8 -*-
"""GAP-PIT-1 只读入场 readiness；不计算两臂收益、不联网、不下单。

用法：
    python scripts/experiment/gap_pit1_readiness_20261217.py
    python scripts/experiment/gap_pit1_readiness_20261217.py --dates 2026-12-15 2026-12-17

默认扫描 gate_samples 全部日期。输出只写本研究目录；原始留痕只读并记录 SHA256。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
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

DEFAULT_OUT = ROOT / "t_io" / "validation" / "gap_pit1_readiness_20261217"


class Inputs:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.records = {}

    def json(self, path: Path):
        path = path.resolve()
        key = str(path.relative_to(self.root)).replace("\\", "/") if path.is_relative_to(self.root) else str(path)
        if not path.exists():
            self.records[key] = {"exists": False}
            return {}
        raw = path.read_bytes()
        self.records[key] = {"exists": True, "bytes": len(raw),
                             "sha256": hashlib.sha256(raw).hexdigest()}
        try:
            return json.loads(raw.decode("utf-8-sig"))
        except Exception as exc:
            self.records[key]["read_error"] = type(exc).__name__
            return {}

    def sorted(self):
        return [{"path": key, **self.records[key]} for key in sorted(self.records)]


def write_json(path: Path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2,
                               sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")


def run(root: Path, out: Path, dates: list[str]):
    inputs = Inputs(root)
    state = root / "t_io" / "state" / "weak_strong_book"
    samples = root / "t_io" / "validation" / "gate_samples"
    results = []
    for date in dates:
        snapshot = inputs.json(samples / f"{date}.json")
        decision = inputs.json(state / f"decision_{date}.json")
        prescreen = inputs.json(state / f"prescreen_{date}.json")
        day_state = inputs.json(state / f"day_state_{date}.json")
        result = G.audit_day(snapshot, decision, prescreen, day_state, date)
        result["inputs"] = {
            "gate_sample": str((samples / f"{date}.json").relative_to(root)).replace("\\", "/"),
            "decision": f"t_io/state/weak_strong_book/decision_{date}.json",
            "prescreen": f"t_io/state/weak_strong_book/prescreen_{date}.json",
            "day_state": f"t_io/state/weak_strong_book/day_state_{date}.json",
        }
        results.append(result)

    # 同时冻结当前实现版本，便于之后确认 readiness 是否由同一规则生成。
    for source in (ROOT / "core" / "osc_gap_pit1.py", Path(__file__).resolve(),
                   ROOT / "execution" / "auto" / "oversold_gap_confirm" / "decision.py",
                   ROOT / "execution" / "auto" / "oversold_gap_confirm" / "hooks.py"):
        inputs.json(source)  # JSON 解析失败不影响 SHA256；这里只把它当二进制输入登记。
        key = str(source.relative_to(inputs.root)).replace("\\", "/")
        inputs.records[key].pop("read_error", None)

    ready = [row for row in results if row["entry_snapshot_ready"]]
    summary = {
        "schema": G.SCHEMA,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "readiness_only": True,
        "production_change_authorized": False,
        "production_ordering": "gap_descending_unchanged",
        "performance_comparison": {
            "status": "not_run/readiness_only",
            "gap_ascending_minus_descending": None,
            "reason": "本脚本不加载后续退出与组合权益，不构造任何收益或闭合样本",
        },
        "sample": {
            "dates": dates,
            "days": len(results),
            "entry_snapshot_ready_days": len(ready),
            "not_run_or_not_applicable_days": len(results) - len(ready),
            "independent_entry_start": G.INDEPENDENT_ENTRY_START,
            "independent_entry_ready_days": sum(row["independent_sample_eligible"] for row in results),
            "open_censored_days": len(ready),
            "closed_round_trips_constructed": 0,
            "closed_round_trip_meaning": "本 readiness 未构造闭合往返；不是对真实持仓状态的断言",
        },
        "required_gates": [
            "snapshot_identity_and_1000_capture",
            "full_candidate_requested_valid_bar_sets",
            "strict_ohlcv_amount_vwap_prev_close_ma20",
            "prescreen_allowed_blocked_unavailable_reconciliation",
            "morning_range_forming_bar_removed",
            "same_decision_evaluate_pool_tradable_picks_gap_cap_reconciliation",
        ],
        "days": results,
        "input_manifest": inputs.sorted(),
    }
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "summary.json", summary)

    fields = ["date", "schema", "sample_role", "status", "candidate_n", "valid_bar_n",
              "coverage_complete", "prescreen_ok", "range_ok", "decision_replay_ok",
              "qualified_n", "pool_n", "picks", "independent_sample_eligible",
              "round_trip_status", "closed_round_trips_constructed", "reasons"]
    with (out / "days.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in results:
            replay = row["decision_replay"]
            writer.writerow({
                "date": row["date"], "schema": row["schema"], "sample_role": row["sample_role"],
                "status": row["status"], "candidate_n": row["coverage"]["expected_count"],
                "valid_bar_n": row["coverage"]["valid_count"],
                "coverage_complete": row["coverage"]["complete"],
                "prescreen_ok": row["prescreen"]["ok"], "range_ok": row["range_proof"]["ok"],
                "decision_replay_ok": replay["ok"], "qualified_n": replay.get("qualified_n"),
                "pool_n": replay.get("pool_n"), "picks": "|".join(replay.get("picks") or []),
                "independent_sample_eligible": row["independent_sample_eligible"],
                "round_trip_status": row["round_trip_status"],
                "closed_round_trips_constructed": 0,
                "reasons": "|".join(row["reasons"]),
            })

    lines = [
        "# GAP-PIT-1 PIT 快照与完整性 readiness", "",
        "> 本报告只审计入场证据，不比较 gap 升降序收益，不构造闭合往返，不授权生产变更。", "",
        f"- 扫描：{len(results)} 日；入场快照通过：{len(ready)} 日。",
        f"- 独立样本起点：{G.INDEPENDENT_ENTRY_START}；独立入场通过：{summary['sample']['independent_entry_ready_days']} 日。",
        "- 闭合往返：0（本工具不加载退出数据）；通过日只标记 `entry_snapshot_ready/open_censored`。",
        "- 生产排序：保持 gap 降序；未设置 `min_gap`。", "",
        "| 日期 | schema | 角色 | 覆盖 | 预筛勾稽 | range | 决策重算 | 合格池 | 状态 |",
        "|---|---:|---|---|---|---|---|---:|---|",
    ]
    for row in results:
        replay = row["decision_replay"]
        lines.append("| {date} | {schema} | {role} | {coverage} | {pre} | {regime} | {replay} | {qualified} | {status} |".format(
            date=row["date"], schema=row["schema"], role=row["sample_role"],
            coverage="通过" if row["coverage"]["complete"] else "失败",
            pre="通过" if row["prescreen"]["ok"] else "失败",
            regime="通过" if row["range_proof"]["ok"] else "失败",
            replay="通过" if replay["ok"] else replay["reason"],
            qualified=replay.get("qualified_n") if replay.get("qualified_n") is not None else "—",
            status=row["status"]))
    lines += ["", "## 未通过原因", ""]
    for row in results:
        if not row["entry_snapshot_ready"]:
            lines.append(f"- {row['date']}：`{'；'.join(row['reasons']) or '未满足必要闸门'}`。")
    lines += ["", "任何一天缺一只、字段非法、预筛集合不一致或决策重算不一致，整日均为 `not_run/insufficient_data`；绝不使用子集排序。", ""]
    (out / "decision.md").write_text("\n".join(lines), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--dates", nargs="*", default=None)
    args = parser.parse_args()
    root = args.root.resolve()
    dates = args.dates
    if not dates:
        sample_dir = root / "t_io" / "validation" / "gate_samples"
        dates = sorted(path.stem for path in sample_dir.glob("*.json"))
    if not dates:
        raise SystemExit("没有 gate_samples；请先用 --dates 指定日期或等待生产快照形成")
    summary = run(root, args.out.resolve(), dates)
    print(json.dumps({"out": str(args.out.resolve()), "sample": summary["sample"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
