# -*- coding: utf-8 -*-
"""OSC 交易级亏损来源与理论可修复空间地图。

只读截至 2026-12-15 的冻结重放、冻结账本和当前前向影子摘要；
不联网、不读取当前开放账本、不修改任何生产交易链。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
V0_DIR = ROOT / "t_io" / "validation" / "osc_highpoint_engine_v0_20261216"
P1_DIR = ROOT / "t_io" / "validation" / "osc_profit_protection_replay_20261216"
V3_DIR = ROOT / "t_io" / "validation" / "osc_p1_residual_v3_20261216"
V5_DIR = ROOT / "t_io" / "validation" / "osc_heat_survival_v5_20261216"
V6_DIR = ROOT / "t_io" / "validation" / "osc_heat_age_p1_v6_20261216"
GAP_DIR = ROOT / "t_io" / "validation" / "gap_range_ordering_w50"
FROZEN_BOOK = ROOT / "doc" / "review" / "dailyReview" / "2026-12-15" / "evidence" / "positions.json"
SHADOW = ROOT / "doc" / "review" / "dailyReview" / "2026-12-17" / "evidence" / "osc_exit_shadow_summary.json"
CALENDAR = ROOT / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
OUT = ROOT / "t_io" / "validation" / "osc_loss_opportunity_map_20261217"
AS_OF = "2026-12-15"
TIME_SPLIT = "2026-11-24"
COST = 0.0006908


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def finite(value):
    if value in (None, ""):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def key(row):
    return str(row["code"]), str(row["entry_date"])


def gap_bucket(value):
    value = finite(value)
    if value is None:
        return "missing"
    pct = value * 100.0
    if pct < 2:
        return "<2%"
    if pct < 5:
        return "2-5%"
    if pct < 8:
        return "5-8%"
    return ">=8%"


def mfe_bucket(value):
    value = finite(value)
    if value is None:
        return "missing"
    if value < 0:
        return "<0%"
    if value < 2:
        return "0-2%"
    if value < 5:
        return "2-5%"
    return ">=5%"


def temp_bucket(value):
    value = finite(value)
    if value is None:
        return "missing"
    if value <= 40:
        return "<=40"
    if value <= 60:
        return "40-60"
    return ">60"


def mean(values):
    values = [float(v) for v in values if finite(v) is not None]
    return sum(values) / len(values) if values else None


def median(values):
    values = sorted(float(v) for v in values if finite(v) is not None)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2.0


def cluster_t(rows, value_key="p1_minus_a_pp"):
    by_day = defaultdict(list)
    for row in rows:
        value = finite(row.get(value_key))
        if value is not None:
            by_day[row["actual_exit_date"]].append(value)
    values = [mean(by_day[day]) for day in sorted(by_day)]
    if len(values) < 3:
        return None
    avg = mean(values)
    variance = sum((x - avg) ** 2 for x in values) / (len(values) - 1)
    return avg / math.sqrt(variance / len(values)) if variance > 0 else None


def group_metrics(rows):
    if not rows:
        return {"n": 0}
    oracle = [r for r in rows if finite(r.get("mfe_pct")) is not None]
    p1_delta = [finite(r.get("p1_minus_a_pp")) for r in rows]
    p1_delta = [x for x in p1_delta if x is not None]
    return {
        "n": len(rows),
        "pop_n": sum(r["pop_nonpop"] == "pop" for r in rows),
        "nonpop_n": sum(r["pop_nonpop"] == "nonpop" for r in rows),
        "actual_mean_net_pct": mean([r["actual_net_pct"] for r in rows]),
        "p1_mean_net_pct": mean([r["p1_net_pct"] for r in rows]),
        "p1_minus_a_mean_pp": mean(p1_delta),
        "p1_minus_a_median_pp": median(p1_delta),
        "p1_minus_a_worst_pp": min(p1_delta) if p1_delta else None,
        "p1_minus_a_cluster_t": cluster_t(rows),
        "actual_losing_n": sum(finite(r["actual_net_pct"]) < 0 for r in rows),
        "p1_losing_n": sum(finite(r["p1_net_pct"]) < 0 for r in rows),
        "p1_changed_n": sum(abs(x) > 1e-12 for x in p1_delta),
        "oracle_label_n": len(oracle),
        "oracle_missing_n": len(rows) - len(oracle),
        "mfe_mean_pct": mean([r["mfe_pct"] for r in oracle]),
        "mfe_median_pct": median([r["mfe_pct"] for r in oracle]),
        "actual_giveback_mean_pp": mean([r["actual_giveback_pp"] for r in oracle]),
        "p1_giveback_mean_pp": mean([r["p1_giveback_pp"] for r in oracle]),
        "p1_residual_giveback_sum_pp": sum(float(r["p1_giveback_pp"]) for r in oracle),
        "mfe_ge_2_n": sum(float(r["mfe_pct"]) >= 2 for r in oracle),
        "mfe_lt_2_n": sum(float(r["mfe_pct"]) < 2 for r in oracle),
        "gap_known_n": sum(finite(r.get("gap")) is not None for r in rows),
    }


def trading_day_offset(calendar, start, timestamp):
    if not timestamp:
        return None
    end = str(timestamp)[:10]
    try:
        return calendar.index(end) - calendar.index(start)
    except ValueError:
        return None


def frozen_gap_map(book):
    result = {}
    for section in ("closed", "open"):
        for code, item in (book.get(section) or {}).items():
            k = (str(code), str(item.get("entry_date") or ""))
            if k in result:
                raise AssertionError(f"冻结账本出现重复持仓键: {k}")
            result[k] = finite(item.get("gap"))
    return result


def build_rows(common, v0_map, p1_map, gaps, calendar, require_p1=True):
    rows = []
    for source in common:
        k = key(source)
        if k not in v0_map or (require_p1 and k not in p1_map):
            raise AssertionError(f"共同样本缺 V0/P1 配对: {k}")
        v0 = v0_map[k]
        p1 = p1_map.get(k)
        entry = finite(source["entry_price"])
        actual = finite(source["a_net"])
        p1_net = finite(source.get("p1_net"))
        if entry is None or entry <= 0 or actual is None or (require_p1 and p1_net is None):
            raise AssertionError(f"共同样本价格或净收益无效: {k}")
        if abs(actual - finite(v0["a_net"])) > 1e-12:
            raise AssertionError(f"共同样本与 V0 源重放不一致: {k}")
        if p1 is not None and p1_net is not None and abs(p1_net - finite(p1["p1_net"])) > 1e-12:
            raise AssertionError(f"共同样本与 P1 源重放不一致: {k}")
        oracle_return = finite(v0.get("oracle_return"))
        oracle_high = finite(v0.get("oracle_high"))
        p1_price = finite(source.get("p1_price"))
        p1_giveback = None
        if oracle_high is not None and p1_price is not None:
            p1_giveback = 100.0 * (oracle_high - p1_price) / entry
        rows.append({
            "code": k[0], "entry_date": k[1], "board": source.get("board"),
            "temp": finite(source.get("temp")), "temp_bucket": temp_bucket(source.get("temp")),
            "dev20": finite(source.get("dev20")), "gap": gaps.get(k),
            "gap_source": "frozen_positions_2026-12-15" if gaps.get(k) is not None else "missing",
            "gap_bucket": gap_bucket(gaps.get(k)),
            "actual_exit_date": source["actual_exit_date"], "actual_reason": source["actual_reason"],
            "freshness": source["freshness"], "main_sample": True,
            "pop_nonpop": "pop" if source["actual_reason"] == "pop_sell" else "nonpop",
            "time_slice": "early" if k[1] <= TIME_SPLIT else "late",
            "consumer_group": "consumer" if source.get("board") == "大消费" else "other",
            "actual_net_pct": actual * 100.0,
            "p1_net_pct": p1_net * 100.0 if p1_net is not None else None,
            "p1_minus_a_pp": (p1_net - actual) * 100.0 if p1_net is not None else None,
            "p1_exit_date": source.get("p1_exit_date"), "p1_exit_time": source.get("p1_exit_time"),
            "p1_reason": source.get("p1_reason"),
            "mfe_pct": oracle_return * 100.0 if oracle_return is not None else None,
            "mfe_bucket": mfe_bucket(oracle_return * 100.0 if oracle_return is not None else None),
            "actual_giveback_pp": finite(v0.get("a_giveback_to_oracle_pp")),
            "p1_giveback_pp": p1_giveback,
            "oracle_day_offset": trading_day_offset(calendar, k[1], v0.get("oracle_time")),
            "oracle_time": v0.get("oracle_time") or None,
        })
    return rows


def groups_for(rows):
    dimensions = {
        "pop_nonpop": lambda r: r["pop_nonpop"],
        "actual_reason": lambda r: r["actual_reason"],
        "mfe_bucket": lambda r: r["mfe_bucket"],
        "gap_bucket": lambda r: r["gap_bucket"],
        "temp_bucket": lambda r: r["temp_bucket"],
        "time_slice": lambda r: r["time_slice"],
        "consumer_group": lambda r: r["consumer_group"],
    }
    output = {"all": group_metrics(rows)}
    for name, getter in dimensions.items():
        labels = sorted({getter(r) for r in rows})
        output[name] = {label: group_metrics([r for r in rows if getter(r) == label]) for label in labels}
    nonpop = [r for r in rows if r["pop_nonpop"] == "nonpop"]
    output["nonpop_mfe_bucket"] = {
        label: group_metrics([r for r in nonpop if r["mfe_bucket"] == label])
        for label in sorted({r["mfe_bucket"] for r in nonpop})}
    output["nonpop_gap_bucket"] = {
        label: group_metrics([r for r in nonpop if r["gap_bucket"] == label])
        for label in sorted({r["gap_bucket"] for r in nonpop})}
    output["oracle_day_offset"] = {
        str(label): group_metrics([r for r in rows if r["oracle_day_offset"] == label])
        for label in sorted({r["oracle_day_offset"] for r in rows if r["oracle_day_offset"] is not None})}
    output["opportunity_decomposition"] = {
        "nonpop_mfe_lt_2": group_metrics([r for r in nonpop if finite(r["mfe_pct"]) is not None
                                          and float(r["mfe_pct"]) < 2]),
        "nonpop_mfe_ge_2": group_metrics([r for r in nonpop if finite(r["mfe_pct"]) is not None
                                          and float(r["mfe_pct"]) >= 2]),
        "pop_all": group_metrics([r for r in rows if r["pop_nonpop"] == "pop"]),
    }
    return output


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_csv(path: Path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def input_audit(paths):
    return {str(p.relative_to(ROOT)): {"sha256": sha256(p), "bytes": p.stat().st_size} for p in paths}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    paths = [V0_DIR / "pairs.csv", P1_DIR / "p1_pairs.csv", V3_DIR / "common_p1.csv",
             FROZEN_BOOK, CALENDAR, SHADOW, V0_DIR / "summary.json", P1_DIR / "summary.json",
             V3_DIR / "summary.json", V5_DIR / "summary.json", V6_DIR / "summary.json",
             GAP_DIR / "summary.json"]
    v0_rows, common = read_csv(paths[0]), read_csv(paths[2])
    p1_rows = read_csv(paths[1])
    if len(common) != 42 or len({key(r) for r in common}) != 42:
        raise AssertionError("主样本必须严格为 42 个唯一共同 fresh 键")
    if any(r["freshness"] != "fresh" for r in common):
        raise AssertionError("主样本混入非 fresh 记录")
    book = read_json(FROZEN_BOOK)
    if book.get("updated_at") != "2026-12-15 14:50:01":
        raise AssertionError("gap 输入不是预期的冻结账本")
    calendar_raw = read_json(CALENDAR)
    calendar = [str(r["date"])[:10] for r in calendar_raw["rows"] if str(r["date"])[:10] <= AS_OF]
    rows = build_rows(common, {key(r): r for r in v0_rows}, {key(r): r for r in p1_rows},
                      frozen_gap_map(book), calendar)
    appendix = build_rows([r for r in v0_rows if key(r) not in {key(x) for x in common}],
                          {key(r): r for r in v0_rows}, {key(r): r for r in p1_rows},
                          frozen_gap_map(book), calendar, require_p1=False)
    # 52 笔附录允许 P1 缺失，但绝不把缺失净收益或 oracle 填成零。
    write_csv(OUT / "trade_map.csv", rows)
    write_csv(OUT / "appendix_non_main_v0.csv", appendix)
    v0_summary, p1_summary = read_json(V0_DIR / "summary.json"), read_json(P1_DIR / "summary.json")
    v3_summary, v5_summary = read_json(V3_DIR / "summary.json"), read_json(V5_DIR / "summary.json")
    v6_summary, gap_summary = read_json(V6_DIR / "summary.json"), read_json(GAP_DIR / "summary.json")
    shadow = read_json(SHADOW)
    p1_fresh = p1_summary["p1"]["groups"]["fresh"]
    p1_nonpop = p1_summary["p1"]["groups"]["nonpop"]
    v0_nonpop = v0_summary["groups"]["nonpop"]
    top5_duration = v5_summary["kaplan_meier"]["top5"]["complete_duration_days"]
    result = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of_complete_day": AS_OF,
        "readiness": "diagnostic_research_only",
        "production_change_authorized": False,
        "scope": {"main_common_fresh_n": len(rows), "appendix_v0_non_main_n": len(appendix),
                  "main_definition": "common_p1.csv 的 42 个 fresh 键；不是独立样本外",
                  "oracle_definition": "实际持有期事后最高价标签，仅作理论上限，不是信号或可成交收益",
                  "roundtrip_cost_assumption": COST,
                  "gap_source": "2026-12-15 14:50:01 冻结账本；不读取当前开放账本"},
        "groups": groups_for(rows),
        "evidence_layers": {
            "historical_mfe_upper_bound": {
                "v0_fresh_n": v0_summary["groups"]["fresh"]["n"],
                "v0_fresh_oracle_n": v0_summary["groups"]["fresh"]["oracle_label_n"],
                "v0_fresh_actual_giveback_mean_pp": v0_summary["groups"]["fresh"]["a_giveback_to_oracle_mean_pp"],
                "v0_nonpop_n": v0_nonpop["n"],
                "v0_nonpop_actual_mean_net_pct": v0_nonpop["a_mean_net_pct"],
                "v0_nonpop_oracle_n": v0_nonpop["oracle_label_n"],
                "v0_nonpop_actual_giveback_mean_pp": v0_nonpop["a_giveback_to_oracle_mean_pp"]},
            "historical_counterfactual": {
                "p1_fresh_n": p1_fresh["n"], "p1_fresh_a_mean_net_pct": p1_fresh["a_mean_net_pct"],
                "p1_fresh_mean_net_pct": p1_fresh["candidate_mean_net_pct"],
                "p1_fresh_delta_mean_pp": p1_fresh["delta_mean_pp"],
                "p1_fresh_delta_worst_pp": p1_fresh["delta_min_pp"],
                "p1_fresh_cluster_t": p1_fresh["cluster_t"],
                "p1_nonpop_n": p1_nonpop["n"], "p1_nonpop_delta_mean_pp": p1_nonpop["delta_mean_pp"],
                "v3_full_fresh_vs_p1": v3_summary["arms"]["full"]["groups"]["fresh"]["against_p1"],
                "p2_event_n": p1_summary["p2"]["valid"],
                "p2_delta_mean_pp": p1_summary["p2"]["groups"]["all"]["delta_mean_pp"],
                "p2_delta_worst_pp": p1_summary["p2"]["groups"]["all"]["delta_min_pp"],
                "v6_verdict": v6_summary.get("verdict"),
                "v6_common_fresh_n": v6_summary["validity"]["main_common_fresh"],
                "v6_common_age_exit_events": v6_summary["validity"]["common_age_exit_events"]},
            "current_forward_shadow": {"updated_at": shadow["updated_at"], "settled_n": shadow["positions"]["settled"],
                                       "open_n": shadow["positions"]["open"], "paired": shadow["paired"],
                                       "by_reason": shadow["by_reason"],
                                       "warning": "7 笔非独立小样本；horizon_expired 的 C 更差，不支持非 pop D+1 10:00 全卖"},
            "descriptive_heat_duration": {"top5_complete_episodes": v5_summary["kaplan_meier"]["top5"]["event_episodes"],
                                          "median_days": top5_duration["median"],
                                          "le2_days_pct": top5_duration["le2_days_pct"],
                                          "warning": "描述性板块生存期，不等于个股卖出信号"},
            "buy_side_data_gap": {"comparison_status": gap_summary["comparison"]["status"],
                                  "closed_roundtrip_n": gap_summary["arms"]["gap_ascending"]["closed_roundtrip_n"],
                                  "approve_ordering_change": gap_summary["approve_ordering_change"]}
        },
        "stop_doing": ["把 oracle 回吐当成可实现收益", "继续用同一历史样本搜索复杂顶部指标或阈值",
                       "把板块热度中位持续期直接转成个股卖出按钮", "在自然前向证据反向时上线非 pop D+1 10:00 全卖",
                       "在完整 PIT 全候选与闭合往返缺失时改 gap 排序"],
        "inputs": input_audit(paths),
    }
    (OUT / "summary.json").write_text(json.dumps(clean(result), ensure_ascii=False, indent=2,
                                                   allow_nan=False), encoding="utf-8")
    print(json.dumps({"out": str(OUT), "main_n": len(rows), "appendix_n": len(appendix),
                      "groups": result["groups"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
