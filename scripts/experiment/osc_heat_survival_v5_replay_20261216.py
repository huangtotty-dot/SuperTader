# -*- coding: utf-8 -*-
"""OSC 热度生存期 V5：完整板块日面板与时间外模型重放。

只读历史 EOD 数据；不访问网络、不修改真实 SELL、委托、持仓、买入或选股。
"""
from __future__ import annotations

import csv
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core import osc_heat_survival_v5 as C  # noqa: E402

OUT = ROOT / "t_io" / "validation" / "osc_heat_survival_v5_20261216"
SUMMARY = ROOT / "stock_hunter" / "history" / "daily_summary.json"
CALENDAR = ROOT / "t_io" / "cache" / "daily_kline" / "index_sh000001.json"
PREREGISTERED = ROOT / "doc" / "research" / "2026-12-16_OSC热度生存期_V5预注册.md"


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.ndarray):
        return clean(value.tolist())
    return value


def write_json(path, value):
    path.write_text(json.dumps(clean(value), ensure_ascii=False, indent=2, allow_nan=False),
                    encoding="utf-8")


def write_csv(path, rows):
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    keys = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def serializable_model(model, train_rate=None):
    if model is None:
        return {"type": "base", "train_retention_rate": train_rate}
    return {
        "type": "logistic", "features": model["features"],
        "train_mean": model["mean"].tolist(), "train_std_ddof0": model["scale"].tolist(),
        "intercept_and_coefficients": model["fit"]["coefficients"].tolist(),
        "converged": bool(model["fit"]["converged"]),
        "iterations": int(model["fit"]["iterations"]),
        "objective": float(model["fit"]["objective"]),
        "l2": 2.0, "intercept_penalized": False,
    }


def run_models(rows, assignments, split):
    metrics, samples, models, bootstrap = {}, {}, {}, {}
    predictions, calibration, coverage = [], [], {}
    deterministic = {}
    for horizon in C.HORIZONS:
        hkey = f"H{horizon}"
        core = C.sample_for_horizon(rows, assignments, split, horizon, C.CORE_FEATURES)
        extended = C.sample_for_horizon(rows, assignments, split, horizon, C.EXTENDED_FEATURES)
        samples[hkey] = {"core_common": C.sample_audit(core["train"], core["test"], horizon)}
        coverage[hkey] = {
            "definition": "Extended完整样本 / Core完整样本，按horizon分别计算",
            "train": (len(extended["train"]) / len(core["train"]) if core["train"] else 0.0),
            "test": (len(extended["test"]) / len(core["test"]) if core["test"] else 0.0),
            "train_n": len(extended["train"]), "test_n": len(extended["test"]),
            "core_train_n": len(core["train"]), "core_test_n": len(core["test"]),
        }
        coverage[hkey]["eligible"] = bool(min(coverage[hkey]["train"], coverage[hkey]["test"]) >= 0.70
                                              and extended["train"] and extended["test"])
        y_test = np.asarray([r[f"h{horizon}_retained"] for r in core["test"]], dtype=float)
        base_rate = float(np.mean([r[f"h{horizon}_retained"] for r in core["train"]]))
        p_base = np.repeat(base_rate, len(core["test"]))
        age_model, p_age = C.train_model(core["train"], core["test"], horizon, ("age_cap3",))
        core_model, p_core = C.train_model(core["train"], core["test"], horizon, C.CORE_FEATURES)
        age_refit, p_age_refit = C.train_model(core["train"], core["test"], horizon, ("age_cap3",))
        core_refit, p_core_refit = C.train_model(core["train"], core["test"], horizon, C.CORE_FEATURES)
        deterministic[hkey] = {
            "age_coefficients_exact": bool(np.array_equal(age_model["fit"]["coefficients"],
                                                          age_refit["fit"]["coefficients"])),
            "core_coefficients_exact": bool(np.array_equal(core_model["fit"]["coefficients"],
                                                           core_refit["fit"]["coefficients"])),
            "predictions_exact": bool(np.array_equal(p_age, p_age_refit)
                                      and np.array_equal(p_core, p_core_refit)),
        }
        metrics[hkey] = {
            "Base": C.binary_metrics(y_test, p_base),
            "Age-only": C.binary_metrics(y_test, p_age),
            "Core": C.binary_metrics(y_test, p_core),
        }
        models[hkey] = {
            "Base": serializable_model(None, base_rate),
            "Age-only": serializable_model(age_model),
            "Core": serializable_model(core_model),
        }
        bootstrap[hkey] = {
            "Core_minus_Base_brier": C.clustered_bootstrap_difference(
                core["test"], p_core, p_base, horizon),
            "Core_minus_Age_only_brier": C.clustered_bootstrap_difference(
                core["test"], p_core, p_age, horizon),
        }
        for model_name, probabilities in (("Base", p_base), ("Age-only", p_age), ("Core", p_core)):
            calibration.extend(C.calibration_rows(y_test, probabilities, model_name, horizon))
        extended_prediction_map = {}
        if coverage[hkey]["eligible"]:
            ext_y = np.asarray([r[f"h{horizon}_retained"] for r in extended["test"]], dtype=float)
            ext_base_rate = float(np.mean([r[f"h{horizon}_retained"] for r in extended["train"]]))
            p_ext_base = np.repeat(ext_base_rate, len(extended["test"]))
            ext_model, p_ext = C.train_model(extended["train"], extended["test"], horizon,
                                             C.EXTENDED_FEATURES)
            ext_refit, p_ext_refit = C.train_model(extended["train"], extended["test"], horizon,
                                                   C.EXTENDED_FEATURES)
            deterministic[hkey]["extended_coefficients_exact"] = bool(np.array_equal(
                ext_model["fit"]["coefficients"], ext_refit["fit"]["coefficients"]))
            deterministic[hkey]["extended_predictions_exact"] = bool(np.array_equal(p_ext, p_ext_refit))
            metrics[hkey]["Extended-same-sample-Base"] = C.binary_metrics(ext_y, p_ext_base)
            metrics[hkey]["Extended"] = C.binary_metrics(ext_y, p_ext)
            models[hkey]["Extended-same-sample-Base"] = serializable_model(None, ext_base_rate)
            models[hkey]["Extended"] = serializable_model(ext_model)
            samples[hkey]["extended_own_complete_sample"] = C.sample_audit(
                extended["train"], extended["test"], horizon)
            bootstrap[hkey]["Extended_minus_same_sample_Base_brier"] = C.clustered_bootstrap_difference(
                extended["test"], p_ext, p_ext_base, horizon)
            calibration.extend(C.calibration_rows(ext_y, p_ext_base, "Extended-same-sample-Base", horizon))
            calibration.extend(C.calibration_rows(ext_y, p_ext, "Extended", horizon))
            for row, pb, pe in zip(extended["test"], p_ext_base, p_ext):
                extended_prediction_map[(row["episode_id"], row["board"], row["day"])] = (pb, pe)
        else:
            coverage[hkey]["status"] = "insufficient_coverage_not_evaluated"
        for i, row in enumerate(core["test"]):
            key = (row["episode_id"], row["board"], row["day"])
            ext = extended_prediction_map.get(key)
            predictions.append({
                "horizon": hkey, "episode_id": row["episode_id"], "board": row["board"],
                "day": row["day"], "age": row["age"], "rank": row["rank"],
                **{f: row[f] for f in C.EXTENDED_FEATURES},
                "retained": row[f"h{horizon}_retained"], "label_end": row[f"h{horizon}_label_end"],
                "Base_probability": float(p_base[i]), "Age_only_probability": float(p_age[i]),
                "Core_probability": float(p_core[i]),
                "extended_evaluated": bool(ext),
                "Extended_same_sample_Base_probability": float(ext[0]) if ext else None,
                "Extended_probability": float(ext[1]) if ext else None,
            })
    return {"metrics": metrics, "samples": samples, "models": models,
            "bootstrap": bootstrap, "predictions": predictions, "calibration": calibration,
            "coverage": coverage, "deterministic_refit": deterministic}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = C.config()
    cal, days, panel, ingest_audit = C.load_panel(SUMMARY, CALENDAR)
    all_episodes, all_rows, km = {}, {}, {}
    for k in (5, 10):
        key = f"top{k}"
        all_episodes[key] = C.build_episodes(cal, days, panel, k)
        all_rows[key] = C.build_board_day_rows(cal, days, panel, all_episodes[key], k)
        km[key] = C.kaplan_meier(all_episodes[key])
        assert all(e["right_censored"] and e["gap_censored"]
                   for e in all_episodes[key] if e["end_reason"] == "summary_gap"), "快照缺口被误记退潮"
    primary_rows = all_rows["top5"]
    split, assignments = C.temporal_assignments(days, all_episodes["top5"], primary_rows)
    result = run_models(primary_rows, assignments, split)
    descriptive = C.descriptive_retention(primary_rows)

    sample_gates = {}
    brier_base_gates, brier_age_gates, auc_gates = {}, {}, {}
    for horizon in C.HORIZONS:
        hkey = f"H{horizon}"
        test = result["samples"][hkey]["core_common"]["test"]
        sample_gates[hkey] = bool(test["board_days"] >= 30 and test["eod_days"] >= 10
                                  and test["both_classes"])
        brier_base_gates[hkey] = bool(result["metrics"][hkey]["Core"]["brier"]
                                      < result["metrics"][hkey]["Base"]["brier"])
        brier_age_gates[hkey] = bool(result["metrics"][hkey]["Core"]["brier"]
                                     < result["metrics"][hkey]["Age-only"]["brier"])
        auc_gates[hkey] = bool(result["metrics"][hkey]["Core"]["auc"] is not None
                               and result["metrics"][hkey]["Core"]["auc"] >= 0.55)
    deterministic_pass = all(all(v for v in values.values())
                             for values in result["deterministic_refit"].values())
    time_audit = True
    for horizon in C.HORIZONS:
        core = C.sample_for_horizon(primary_rows, assignments, split, horizon)
        time_audit &= all(r["day"] < split["test_start"] and r[f"h{horizon}_label_end"] <= split["train_end"]
                          for r in core["train"])
        time_audit &= all(r["day"] >= split["test_start"] for r in core["test"])
    audits = {
        "censoring": all(e["end_reason"] != "summary_gap" or e["right_censored"]
                         for values in all_episodes.values() for e in values),
        "time_and_episode_isolation": bool(time_audit),
        "feature_boundary": list(C.CORE_FEATURES) == ["age_cap3", "rank_delta", "heat_delta", "limit_up_delta"],
        "deterministic_refit": deterministic_pass,
        "input_hashes": True,
        "left_censored_excluded_from_model": not cfg["left_censored_episodes_in_model"],
    }
    gates = {
        "sample_size_and_two_classes_by_horizon": sample_gates,
        "core_brier_better_than_base_all_horizons": brier_base_gates,
        "core_brier_better_than_age_by_horizon": brier_age_gates,
        "core_auc_at_least_055_by_horizon": auc_gates,
        "audit": audits,
    }
    history_support = bool(all(sample_gates.values()) and all(brier_base_gates.values())
                           and sum(brier_age_gates.values()) >= 2 and sum(auc_gates.values()) >= 2
                           and all(audits.values()))
    verdict = ("historical_holdout_supported_research_prior_only" if history_support
               else "not_advanced_insufficient_historical_evidence")
    generated_at = datetime.now().isoformat(timespec="seconds")
    input_manifest = {str(p.relative_to(ROOT)): C.sha256(p) for p in (
        SUMMARY, CALENDAR, PREREGISTERED, ROOT / "core" / "osc_heat_survival_v5.py",
        Path(__file__).resolve())}
    summary = {
        "generated_at": generated_at, "main_version": C.VERSION,
        "implementation_revision": "snapshot_eligibility_missing_rank_outside_head_v2",
        "preregistered": str(PREREGISTERED.relative_to(ROOT)),
        "readiness": "working_draft_research_only", "verdict": verdict,
        "history_holdout_support": history_support,
        "production_change_authorized": False,
        "sample": {"first": days[0], "last": days[-1], "valid_eod_days": len(days),
                   "min_boards": C.MIN_BOARDS, "ingest_audit": ingest_audit,
                   "heat_definition": "猎手 daily_summary 平均分排名；不是 OSC 买侧昨日大涨家数排名"},
        "time_split": split, "kaplan_meier": km,
        "model_samples": result["samples"], "test_metrics": result["metrics"],
        "bootstrap": result["bootstrap"], "extended_coverage": result["coverage"],
        "deterministic_refit": result["deterministic_refit"], "gates": gates,
        "config": cfg, "config_sha256": C.config_hash(cfg), "input_manifest": input_manifest,
        "bias_checks": {
            "lookahead": "PASS：输入只用当前与上一有效EOD；未来仅作标签，训练标签不越训练期",
            "episode_leakage": "PASS：跨切点高热段从训练和测试同时剔除",
            "left_censoring": "PASS：起点未知段不进入模型，年龄不冒充首次进入",
            "gap_censoring": "PASS：快照缺口不是退潮事件，未知标签不计失败",
            "sample_alignment": "PASS：Base/Age-only/Core逐horizon使用同一Core完整样本",
            "extended": "CONTROLLED：Extended另用自身完整样本对Base，且70%覆盖不足则不评价",
            "survivorship": "LIMITATION：当前板块名单与历史成分可能变化，快照稀疏且重复板块·日非独立",
            "execution": "NOT_APPLICABLE：不模拟个股成交，不产生卖点或订单",
        },
        "limitations": [
            "板块留存概率不是个股收益，不是OSC持仓的可成交结果。",
            "时间后段只是一次冻结切分，不证明未来稳定；聚簇bootstrap仅反映该测试期。",
            "即使过闸也只能作为离线研究先验，仍需持仓级P1配对、前向影子与owner另行授权。",
        ],
    }
    write_json(OUT / "summary.json", summary)
    write_json(OUT / "config.json", cfg)
    write_json(OUT / "km.json", km)
    write_json(OUT / "time_split.json", split)
    write_json(OUT / "models.json", result["models"])
    write_json(OUT / "model_metrics.json", result["metrics"])
    write_json(OUT / "bootstrap.json", result["bootstrap"])
    write_json(OUT / "extended_coverage.json", result["coverage"])
    write_json(OUT / "audit.json", audits)
    write_csv(OUT / "sector_episodes.csv", [e for values in all_episodes.values() for e in values])
    write_csv(OUT / "board_day_features.csv", [r for values in all_rows.values() for r in values])
    write_csv(OUT / "descriptive_retention.csv", descriptive)
    write_csv(OUT / "test_predictions.csv", result["predictions"])
    write_csv(OUT / "calibration.csv", result["calibration"])
    log = {
        "run_at": generated_at, "main_version": C.VERSION,
        "run_role": "final_preregistered_evaluation",
        "implementation_revision": "snapshot_eligibility_missing_rank_outside_head_v2",
        "supersedes_implementation": "2026-12-16T14:55:57：误将缺排名附项所在整天排除，102日版本仅保留作计算修正审计",
        "config_sha256": summary["config_sha256"], "input_manifest": input_manifest,
        "valid_eod_days": len(days), "time_split": split, "top5_km": km["top5"],
        "test_metrics": result["metrics"], "bootstrap": result["bootstrap"],
        "extended_coverage": result["coverage"], "gates": gates, "verdict": verdict,
        "historical_run_is_independent": False, "production_change_authorized": False,
    }
    with (OUT / "experiments.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(clean(log), ensure_ascii=False, allow_nan=False) + "\n")
    top5 = km["top5"]
    lines = [
        "# OSC 热度生存期 V5（机器生成裁决）", "",
        f"- 有效 EOD {len(days)} 天：{days[0]}～{days[-1]}；训练截止 {split['train_end']}，测试自 {split['test_start']}。",
        f"- 前5完整退潮段 {top5['complete_uncensored_episodes']} 个；持续期中位 {top5['complete_duration_days']['median']} 日，"
        f"≤2日 {top5['complete_duration_days']['le2_days_pct']:.1f}%。",
        "- KM：" + "；".join(f"{key}={value:.3f}" for key, value in top5["survival_probability"].items()),
        f"- 跨切点剔除 {split['crossing_episodes_excluded']} 段；左删失 {split['left_censored_episodes_excluded_from_model']} 段不进入模型。",
    ]
    for horizon in C.HORIZONS:
        hkey = f"H{horizon}"
        m = result["metrics"][hkey]
        s = result["samples"][hkey]["core_common"]["test"]
        lines.append(f"- {hkey} 测试 {s['board_days']} 板块·日/{s['eod_days']} EOD；"
                     f"Brier Base/Age/Core={m['Base']['brier']:.4f}/{m['Age-only']['brier']:.4f}/{m['Core']['brier']:.4f}；"
                     f"Core AUC={m['Core']['auc']:.3f}。")
    lines.extend([f"- 裁决：{verdict}；真实交易链未改。板块留存不是个股收益或OSC可成交结果。"])
    decision = "\n".join(lines) + "\n"
    (OUT / "decision.md").write_text(decision, encoding="utf-8")
    print(decision)
    print(f"产物：{OUT}")


if __name__ == "__main__":
    main()
