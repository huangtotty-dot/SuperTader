# -*- coding: utf-8 -*-
"""OSC 高点捕捉引擎 V0 预注册逐棒重放；只写独立 validation，不下单。"""
from __future__ import annotations

import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_highpoint_engine as H  # noqa: E402
from scripts.experiment import osc_profit_protection_replay_20261216 as B  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_highpoint_engine_v0_20261216"
AS_OF = B.AS_OF
COST = B.COST


def load_bars(code):
    raw = B.read_json(B.MINS_DIR / f"{code}{B.suffix(code)}_5min.json", {}) or {}
    rows = []
    for item in raw.get("rows") or []:
        time = str(item.get("time") or "")
        values = {k: B.number(item.get(k)) for k in ("open", "high", "low", "close")}
        try:
            volume = float(item.get("volume"))
        except (TypeError, ValueError, OverflowError):
            continue
        if (len(time) < 16 or time[:10] > AS_OF or any(v is None for v in values.values())
                or values["high"] < values["low"] or not np.isfinite(volume) or volume < 0):
            continue
        rows.append({"time": time, **values, "volume": volume})
    return H.prepare_bars(rows) if rows else H.prepare_bars([])


def load_eod(calendar):
    raw = B.read_json(B.SUMMARY_FP, {}) or {}
    cal_set = set(calendar)
    out = {}
    for compact, items in raw.items():
        compact = str(compact)
        if len(compact) != 8 or not compact.isdigit() or len(items or []) < 16:
            continue
        day = f"{compact[:4]}-{compact[4:6]}-{compact[6:]}"
        if day > AS_OF or day not in cal_set:
            continue
        out[day] = {str(x.get("板块") or "").strip(): x for x in items
                    if str(x.get("板块") or "").strip()}
    return out


def num(value):
    try:
        value = float(value)
        return value if np.isfinite(value) else None
    except (TypeError, ValueError, OverflowError):
        return None


def sector_at(eod, calendar, day, board):
    idx = calendar.index(day)
    if idx < 2:
        return {"status": "insufficient_eod", "as_of": None}
    prev2, prev1 = calendar[idx - 2], calendar[idx - 1]
    old, new = (eod.get(prev2) or {}).get(board), (eod.get(prev1) or {}).get(board)
    if not old or not new:
        return {"status": "missing_board_eod", "as_of": prev1}
    rank_old, rank_new = int(old.get("排名") or 9999), int(new.get("排名") or 9999)
    limit_old, limit_new = num(old.get("涨停数")), num(new.get("涨停数"))
    heat_old, heat_new = num(old.get("热度")), num(new.get("热度"))
    return {
        "status": "ok", "as_of": prev1, "rank_prev2": rank_old, "rank_prev1": rank_new,
        "rank_delta": rank_old - rank_new, "dropout_top5": rank_old <= 5 < rank_new,
        "limit_up": limit_new,
        "limit_up_delta": (limit_new - limit_old) if limit_old is not None and limit_new is not None else None,
        "heat": heat_new,
        "heat_delta": (heat_new - heat_old) if heat_old is not None and heat_new is not None else None,
        "avg_return_pct": num(new.get("平均涨幅")), "amount_ratio": num(new.get("成交额放大倍数")),
        "up_share_pct": num(new.get("上涨家数占比%")),
    }


def oracle_for_position(rec, calendar, frames):
    """只作事后评价标签；绝不传入 evaluate_bar。"""
    frame = frames[rec["code"]]
    by_time = {str(r["time"]): r for r in frame.to_dict("records")}
    idx = {d: i for i, d in enumerate(calendar)}
    pop = rec["actual_reason"] == "pop_sell"
    highs = []
    for day_i in range(idx[rec["entry_date"]] + 1, idx[rec["actual_exit_date"]] + 1):
        day = calendar[day_i]
        expected = B.expected_times(pop_day=pop and day == rec["actual_exit_date"])
        for hhmm in expected:
            key = f"{day} {hhmm}:00"
            if key in by_time:
                highs.append((float(by_time[key]["high"]), key))
    if not highs:
        return None, None
    return max(highs, key=lambda x: x[0])


def replay(rows, calendar, decisions, eod, evaluator=None):
    """默认逐棒逻辑与 V0 完全一致；研究 challenger 可注入因果 evaluator。"""
    idx = {d: i for i, d in enumerate(calendar)}
    codes = sorted({r["code"] for r in rows})
    frames = {code: load_bars(code) for code in codes}
    valid, invalid, traces = [], [], []
    for rec in rows:
        code, entry_date, actual_exit = rec["code"], rec["entry_date"], rec["actual_exit_date"]
        frame = frames[code]
        records = frame.to_dict("records")
        by_time = {r["time"]: (i, r) for i, r in enumerate(records)}
        pop = rec["actual_reason"] == "pop_sell"
        state, result, failure = {}, None, None
        for day_i in range(idx[entry_date] + 1, idx[actual_exit] + 1):
            day = calendar[day_i]
            is_pop_day = pop and day == actual_exit
            expected = B.expected_times(pop_day=is_pop_day)
            missing = [t for t in expected if f"{day} {t}:00" not in by_time]
            if missing:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺5分钟棒 {len(missing)}个"}
                break
            sector = sector_at(eod, calendar, day, rec["board"])
            held = day_i - idx[entry_date]
            for j, hhmm in enumerate(expected[:-1]):
                key = f"{day} {hhmm}:00"
                next_key = f"{day} {expected[j + 1]}:00"
                pos, bar = by_time[key]
                _, next_bar = by_time[next_key]
                prev = records[pos - 1] if pos > 0 else None
                if int(bar["history_n"]) < H.DEFAULT_CONFIG["warmup_bars"] or not np.isfinite(bar["atr14"]):
                    failure = {"status": "insufficient_warmup", "detail": f"{key} 指标预热不足"}
                    break
                if evaluator is None:
                    signal = H.evaluate_bar(bar, prev, state, sector,
                                            rec["entry_price"], rec["target_pct"])
                else:
                    signal = evaluator(bar, prev, state, sector, rec, held, hhmm)
                state = {"armed": signal["armed"], "peak_price": signal["peak_price"]}
                trace = {"code": code, "entry_date": entry_date, "signal_time": key,
                         "next_bar_time": next_key, "sector_eod_date": sector.get("as_of"),
                         **{k: v for k, v in signal.items() if k != "rules"},
                         "rules": "|".join(signal["rules"]), "execution": "none"}
                if signal["rules"]:
                    if not H.next_bar_sell_feasible(bar, next_bar):
                        trace["execution"] = "locked_sell_skip"
                        traces.append(trace)
                        continue
                    trace["execution"] = "hypothetical_next_open"
                    traces.append(trace)
                    px = float(next_bar["open"])
                    result = {"h_price": px, "h_exit_date": day, "h_exit_time": next_bar["time"][11:16],
                              "h_reason": signal["signal"], "h_signal_time": key,
                              "h_price_source": "tushare_5min_next_open",
                              "h_same_day_baseline_assumption": False}
                    break
                traces.append(trace)
            if failure or result is not None:
                break
            if is_pop_day:
                result = {"h_price": rec["a_price"], "h_exit_date": day, "h_exit_time": "10:00",
                          "h_reason": "original_pop_exit", "h_signal_time": None,
                          "h_price_source": "actual_baseline_same_day",
                          "h_same_day_baseline_assumption": rec["actual_exit_legs"] > 1}
                break
            decision = decisions.get((code, entry_date, day))
            if not decision or decision["price"] is None:
                failure = {"status": "invalid_coverage", "detail": f"{day} 缺14:50原决策价"}
                break
            held = day_i - idx[entry_date]
            reason = B.original_rule(rec, day, held, decision["price"])
            if reason != "hold":
                if day != actual_exit or reason != rec["actual_reason"]:
                    failure = {"status": "invalid_baseline_trajectory",
                               "detail": f"{day} 原规则应{reason}，与真实退出轨迹不一致"}
                    break
                result = {"h_price": rec["a_price"], "h_exit_date": day, "h_exit_time": "14:50",
                          "h_reason": "original_" + reason, "h_signal_time": None,
                          "h_price_source": "actual_baseline_same_day",
                          "h_same_day_baseline_assumption": True}
                break
        if failure:
            invalid.append({**rec, "arm": "H0", **failure})
            continue
        if result is None:
            invalid.append({**rec, "arm": "H0", "status": "invalid_coverage",
                            "detail": "未形成可结算反事实退出"})
            continue
        oracle_high, oracle_time = oracle_for_position(rec, calendar, frames)
        h_net = result["h_price"] / rec["entry_price"] - 1 - COST
        row = {**rec, **result, "h_net": h_net,
               "h_delta_pp": 100 * (h_net - rec["a_net"]),
               "oracle_high": oracle_high, "oracle_time": oracle_time,
               "oracle_return": (oracle_high / rec["entry_price"] - 1) if oracle_high else None,
               "h_giveback_to_oracle_pp": (100 * (oracle_high - result["h_price"]) / rec["entry_price"])
                                          if oracle_high else None,
               "a_giveback_to_oracle_pp": (100 * (oracle_high - rec["a_price"]) / rec["entry_price"])
                                          if oracle_high else None}
        if oracle_high and oracle_high > rec["entry_price"]:
            denom = oracle_high - rec["entry_price"]
            row["h_capture_ratio"] = (result["h_price"] - rec["entry_price"]) / denom
            row["a_capture_ratio"] = (rec["a_price"] - rec["entry_price"]) / denom
        valid.append(row)
    return valid, invalid, traces


def metrics(rows, prefix="h"):
    if not rows:
        return {"n": 0}
    out = B.metrics(rows, prefix)
    captures_h = [r["h_capture_ratio"] for r in rows if r.get("h_capture_ratio") is not None]
    captures_a = [r["a_capture_ratio"] for r in rows if r.get("a_capture_ratio") is not None]
    out["oracle_label_n"] = len(captures_h)
    out["h_capture_ratio_mean"] = float(np.mean(captures_h)) if captures_h else None
    out["a_capture_ratio_mean"] = float(np.mean(captures_a)) if captures_a else None
    out["h_capture_ratio_median"] = float(np.median(captures_h)) if captures_h else None
    out["a_capture_ratio_median"] = float(np.median(captures_a)) if captures_a else None
    out["h_giveback_to_oracle_mean_pp"] = float(np.mean(
        [r["h_giveback_to_oracle_pp"] for r in rows if r.get("h_giveback_to_oracle_pp") is not None]))
    out["a_giveback_to_oracle_mean_pp"] = float(np.mean(
        [r["a_giveback_to_oracle_pp"] for r in rows if r.get("a_giveback_to_oracle_pp") is not None]))
    return out


def with_impact(rows, bps):
    out = []
    for row in rows:
        item = dict(row)
        # 只有独立信号产生的假想成交才加收冲击；原真实同日退出与 A 是同一笔价格假设。
        px = row["h_price"]
        if str(row["h_reason"]).startswith("EXIT_"):
            px *= 1.0 - bps / 10000.0
        item["h_net"] = px / row["entry_price"] - 1 - COST
        item["h_delta_pp"] = 100 * (item["h_net"] - row["a_net"])
        out.append(item)
    return out


def matched_p1_comparison(fresh_rows):
    """与候选㊲ P1 在相同 fresh 持仓上比较，禁止用不同样本的均值判优劣。"""
    path = B.OUT / "p1_pairs.csv"
    if not path.exists():
        return [], {"status": "p1_pairs_missing"}
    with path.open(encoding="utf-8-sig", newline="") as f:
        p1_rows = list(csv.DictReader(f))
    p1_map = {(r["code"], r["entry_date"]): r for r in p1_rows if r["freshness"] == "fresh"}
    paired = []
    for row in fresh_rows:
        other = p1_map.get((row["code"], row["entry_date"]))
        if other is None:
            continue
        delta = 100 * (row["h_net"] - float(other["p1_net"]))
        paired.append({"code": row["code"], "entry_date": row["entry_date"],
                       "actual_exit_date": row["actual_exit_date"], "board": row["board"],
                       "h_reason": row["h_reason"], "h_net": row["h_net"],
                       "p1_net": float(other["p1_net"]), "h_minus_p1_pp": delta})
    if not paired:
        return paired, {"n": 0}
    deltas = np.asarray([r["h_minus_p1_pp"] for r in paired])
    by_day = {}
    for row in paired:
        by_day.setdefault(row["actual_exit_date"], []).append(row["h_minus_p1_pp"])
    day_means = [float(np.mean(by_day[d])) for d in sorted(by_day)]
    return paired, {
        "n": len(paired), "h_mean_net_pct": float(np.mean([r["h_net"] for r in paired]) * 100),
        "p1_mean_net_pct": float(np.mean([r["p1_net"] for r in paired]) * 100),
        "h_minus_p1_mean_pp": float(deltas.mean()), "h_minus_p1_median_pp": float(np.median(deltas)),
        "h_minus_p1_min_pp": float(deltas.min()),
        "h_better_n": int((deltas > 0).sum()), "h_worse_n": int((deltas < 0).sum()),
        "unchanged_n": int((deltas == 0).sum()), "cluster_days": len(day_means),
        "cluster_t": B.tstat(day_means),
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    calendar = B.load_calendar()
    rows, baseline_invalid, open_rows, book = B.baseline_rows(calendar)
    decisions = B.load_close_decisions()
    eod = load_eod(calendar)
    valid, invalid, traces = replay(rows, calendar, decisions, eod)
    all_invalid = baseline_invalid + invalid
    fresh = [r for r in valid if r["freshness"] == "fresh"]
    p1_paired, p1_comparison = matched_p1_comparison(fresh)

    groups = {}
    for name, pred in (
        ("all", lambda r: True), ("fresh", lambda r: r["freshness"] == "fresh"),
        ("nonfresh", lambda r: r["freshness"] != "fresh"),
        ("pop", lambda r: r["actual_reason"] == "pop_sell"),
        ("nonpop", lambda r: r["actual_reason"] != "pop_sell"),
        ("consumer", lambda r: r["board"] == "大消费"),
    ):
        groups[name] = metrics([r for r in valid if pred(r)])

    entry_days = sorted({r["entry_date"] for r in fresh})
    split_date = entry_days[int(np.floor(0.7 * (len(entry_days) - 1)))] if entry_days else None
    early = [r for r in fresh if split_date and r["entry_date"] <= split_date]
    late = [r for r in fresh if split_date and r["entry_date"] > split_date]
    impacts = {str(bps): metrics(with_impact(fresh, bps)) for bps in (0, 10, 20)}
    by_reason = {}
    for reason in sorted({r["h_reason"] for r in valid}):
        by_reason[reason] = metrics([r for r in valid if r["h_reason"] == reason])

    config_text = json.dumps(H.DEFAULT_CONFIG, ensure_ascii=False, sort_keys=True)
    config_hash = hashlib.sha256(config_text.encode("utf-8")).hexdigest()
    summary = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "as_of_complete_day": AS_OF, "engine_version": H.VERSION, "config": H.DEFAULT_CONFIG,
        "config_sha256": config_hash,
        "preregistered": "doc/research/2026-12-16_OSC高点捕捉引擎_V0预注册.md",
        "readiness": "working_draft_research_only", "production_change_authorized": False,
        "baseline": {"structured_closed": len(rows), "invalid": len(baseline_invalid),
                     "open_censored": len(open_rows), "ledger_updated_at": book.get("updated_at")},
        "valid": len(valid), "invalid": len(invalid), "fresh_valid": len(fresh),
        "signal_exit_n": sum(str(r["h_reason"]).startswith("EXIT_") for r in valid),
        "fresh_signal_exit_n": sum(str(r["h_reason"]).startswith("EXIT_") for r in fresh),
        "groups": groups,
        "temporal_robustness": {"method": "fresh唯一入场日70%分位；不是未见样本外",
                                 "split_date": split_date, "early": metrics(early), "late": metrics(late)},
        "impact_robustness_fresh": impacts, "by_exit_reason": by_reason,
        "matched_p1_fresh": p1_comparison,
        "bias_checks": {
            "lookahead": "PASS：逐棒因果指标；板块只用前一完整EOD；信号下一棒open成交",
            "survivorship": "PASS_WITH_LIMIT：股票样本来自真实已结算账本；非当前watchlist回填；板块标签取账本",
            "stale_price": "PASS_WITH_EXCLUSIONS：缺预期棒/预热/原决策价列invalid，不静默回退A",
            "feasibility": "PARTIAL：一字下跌棒不成交；5分钟无法验证排队、部分成交和真实滑点",
            "corporate_actions": "INHERITED_LIMIT：沿用候选㊲账本与行情同价基，未另建逐日公司行动核对",
            "test_window": "NONE：时间切片不是未见test；任何后续调参都会留痕并升级版本",
        },
        "limitations": [
            "事件级卖侧研究，不是组合CAGR/Sharpe或alpha证明。",
            "历史样本已参与需求讨论，早期/晚期只作稳健性，不能冒充样本外。",
            "事后oracle高点只作评价标签，不能作为可成交收益或训练时可见输入。",
            "真实D+1 pop之后不使用个股行情；候选未提前退出时沿用原真实同日退出假设。",
        ],
        "input_manifest": {str(p.relative_to(ROOT)): B.sha256(p) for p in
                           (B.BOOK_DIR / "positions.json", B.SUMMARY_FP,
                            B.DAILY_DIR / "index_sh000001.json", ROOT / "core" / "osc_highpoint_engine.py")},
    }
    B.write_json(OUT / "summary.json", summary)
    B.write_json(OUT / "config.json", H.DEFAULT_CONFIG)
    B.write_csv(OUT / "pairs.csv", valid)
    B.write_csv(OUT / "signals.csv", traces)
    B.write_csv(OUT / "matched_p1.csv", p1_paired)
    B.write_csv(OUT / "invalid_samples.csv", all_invalid)
    B.write_csv(OUT / "open_censored.csv", open_rows)
    log = {"run_at": summary["generated_at"], "engine_version": H.VERSION,
           "config_sha256": config_hash, "as_of": AS_OF, "valid": len(valid),
           "fresh_valid": len(fresh), "fresh_metrics": groups["fresh"],
           "split_date": split_date, "early": metrics(early), "late": metrics(late),
           "matched_p1_fresh": p1_comparison,
           "verdict": "research_only_no_production_gate"}
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(B.clean(log), ensure_ascii=False, allow_nan=False) + "\n")

    fresh_m = groups["fresh"]
    decision = f"""# OSC 高点捕捉引擎 V0 重放（机器生成）

- fresh 有效 {len(fresh)}；信号退出 {summary['fresh_signal_exit_n']}；无效 {len(invalid)}；开放仓删失 {len(open_rows)}。
- H−A 均值 {fresh_m.get('delta_mean_pp', 0):+.3f}pp，中位 {fresh_m.get('delta_median_pp', 0):+.3f}pp，聚簇t={fresh_m.get('cluster_t')}，最差 {fresh_m.get('delta_min_pp', 0):+.3f}pp。
- A/H 绝对平均净收益 {fresh_m.get('a_mean_net_pct', 0):+.3f}%/{fresh_m.get('candidate_mean_net_pct', 0):+.3f}%。
- 同样本 H−P1：n={p1_comparison.get('n', 0)}，均值 {p1_comparison.get('h_minus_p1_mean_pp', 0):+.3f}pp，中位 {p1_comparison.get('h_minus_p1_median_pp', 0):+.3f}pp。
- 早期/晚期与10/20bp冲击见 summary.json。**研究结论，不是生产晋级或交易指令。**
"""
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    assert all(np.isclose(r["h_delta_pp"], 100 * (r["h_net"] - r["a_net"])) for r in valid)
    assert all(r["h_exit_date"] > r["entry_date"] for r in valid)
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
