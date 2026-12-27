from __future__ import annotations

import csv
import hashlib
import json
import math
import random
import statistics
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(r"E:\superTrader")
BASE = ROOT / "t_io" / "validation" / "osc_pit_rebuild1"
A = BASE / "run_20261226_a"
B = BASE / "run_20261226_b"
OUT = ROOT / ".agent_tmp" / "osc_pit_rebuild1_acceptance_checks.json"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path: Path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def fnum(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def bootstrap(by_date, mode, iters=4000, seed=20261226, block=5):
    dates = sorted(d for d in by_date if by_date[d])
    n = len(dates)
    rng = random.Random(seed)
    daily = [statistics.mean(by_date[d]) for d in dates]
    samples = []
    for _ in range(iters):
        if mode == "trade_cluster":
            picked = rng.choices(range(n), k=n)
            values = [v for i in picked for v in by_date[dates[i]]]
            samples.append(statistics.mean(values))
        elif mode == "daily_cluster":
            picked = rng.choices(range(n), k=n)
            samples.append(statistics.mean(daily[i] for i in picked))
        elif mode == "circular_block":
            values = []
            while len(values) < n:
                start = rng.randrange(n)
                values.extend(daily[(start + k) % n] for k in range(block))
            samples.append(statistics.mean(values[:n]))
    samples.sort()
    return [samples[int(iters * 0.025)], samples[min(iters - 1, int(iters * 0.975))]]


def limit_ratio(code, name=""):
    code = str(code or "")
    if "ST" in str(name or "").upper():
        return 0.05
    if code.startswith(("300", "301", "688", "689")):
        return 0.20
    if code.startswith(("4", "8", "920")):
        return 0.30
    return 0.10


def cent_up(value):
    return float(Decimal(str(float(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


result = {}
core_files = [
    "preregistration.json", "source_inventory.csv", "data_quality.csv",
    "selection_log.csv", "trades.csv", "returns_by_period.csv", "statistics.json",
    "version_comparability.csv", "portfolio_reconciliation.csv", "mechanism_results.csv",
    "oos_results.json", "core_digest.json", "decision.md",
]
result["artifact_compare"] = {
    name: {"a_sha256": sha(A / name), "b_sha256": sha(B / name), "identical": sha(A / name) == sha(B / name)}
    for name in core_files
}

manifest_a = load_json(A / "run_manifest.json")
manifest_b = load_json(B / "run_manifest.json")
result["manifest"] = {
    "input_count_a": len(manifest_a.get("inputs") or []),
    "input_count_b": len(manifest_b.get("inputs") or []),
    "inputs_identical": manifest_a.get("inputs") == manifest_b.get("inputs"),
    "code_files_identical": manifest_a.get("code_files") == manifest_b.get("code_files"),
    "git_identical": manifest_a.get("git") == manifest_b.get("git"),
    "artifact_hash_mismatches_a": [],
    "artifact_hash_mismatches_b": [],
    "current_code_hash_mismatches": [],
}
for label, base, man in (("a", A, manifest_a), ("b", B, manifest_b)):
    for name, rec in (man.get("artifacts") or {}).items():
        fp = base / name
        if not fp.exists() or sha(fp) != rec.get("sha256"):
            result["manifest"][f"artifact_hash_mismatches_{label}"].append(name)
for rec in manifest_a.get("code_files") or []:
    raw = rec.get("path")
    if not raw:
        continue
    fp = Path(raw)
    if not fp.is_absolute():
        fp = ROOT / fp
    if not fp.exists() or sha(fp) != rec.get("sha256"):
        result["manifest"]["current_code_hash_mismatches"].append(raw)

frozen = load_json(A / "frozen_input_manifest.json")
frozen_paths = [Path(r["frozen_path"]) for r in frozen.get("files") or [] if r.get("frozen_path")]
result["frozen_input"] = {
    "frozen_root": frozen.get("frozen_root"),
    "file_count": len(frozen_paths),
    "declared_file_count": frozen.get("file_count"),
    "total_bytes": frozen.get("total_bytes"),
    "outside_workspace_count": sum(1 for p in frozen_paths if ROOT not in p.parents),
    "all_manifest_copies_identical": sha(A / "frozen_input_manifest.json") == sha(B / "frozen_input_manifest.json"),
}

trades = rows(A / "trades.csv")
stats = load_json(A / "statistics.json")
resolved = [r for r in trades if r["status"] == "resolved"]
nonresolved = [r for r in trades if r["status"] != "resolved"]
values = [float(r["ret_net_pct"]) for r in resolved]
by_date = defaultdict(list)
for r in resolved:
    by_date[r["date"]].append(float(r["ret_net_pct"]))
daily = [statistics.mean(by_date[d]) for d in sorted(by_date)]
keys = [(r["date"], r["code"]) for r in trades]
result["trades"] = {
    "rows": len(trades),
    "status_counts": dict(Counter(r["status"] for r in trades)),
    "duplicate_date_code": len(keys) - len(set(keys)),
    "nonresolved_with_return": sum(bool(r.get("ret_net_pct")) for r in nonresolved),
    "resolved_without_return": sum(not bool(r.get("ret_net_pct")) for r in resolved),
    "all_proxy": all(r.get("data_grade") == "proxy_replay" and r.get("production_ready") == "False" for r in trades),
    "mean_pct": statistics.mean(values),
    "median_pct": statistics.median(values),
    "std_pct": statistics.stdev(values),
    "win_rate_pct": sum(v > 0 for v in values) / len(values) * 100,
    "daily_equal_mean_pct": statistics.mean(daily),
    "trade_ci95_recomputed": bootstrap(by_date, "trade_cluster"),
    "daily_ci95_recomputed": bootstrap(by_date, "daily_cluster"),
    "block_ci95_recomputed": bootstrap(by_date, "circular_block"),
}
result["trades"]["mean_matches"] = math.isclose(result["trades"]["mean_pct"], stats["trade_weighted"]["mean_pct"], abs_tol=1e-12)
result["trades"]["daily_mean_matches"] = math.isclose(result["trades"]["daily_equal_mean_pct"], stats["daily_equal_weight"]["mean_pct"], abs_tol=1e-12)
result["trades"]["trade_ci_matches"] = result["trades"]["trade_ci95_recomputed"] == stats["trade_weighted"]["ci95"]
result["trades"]["daily_ci_matches"] = result["trades"]["daily_ci95_recomputed"] == stats["daily_equal_weight"]["ci95"]
result["trades"]["block_ci_matches"] = result["trades"]["block_ci95_recomputed"] == stats["time_block_sensitivity"]["ci95"]

no_fill = [r for r in trades if r["status"] == "no_fill"]
limit_consistent = 0
one_price = 0
for r in no_fill:
    lo, hi, cl, pc = map(float, (r["low"], r["high"], r["entry"], r["prev_close"]))
    lu = cent_up(pc * (1 + limit_ratio(r["code"], r.get("name", ""))))
    limit_consistent += int(abs(hi - cl) < 1e-9 and cl >= lu - 0.005)
    one_price += int(abs(lo - hi) < 1e-9 and abs(hi - cl) < 1e-9)
result["no_fill_limit_up"] = {
    "count": len(no_fill),
    "consistent_with_implemented_high_close_rule": limit_consistent,
    "one_price_low_high_close": one_price,
    "high_close_but_low_below": len(no_fill) - one_price,
}

period = rows(A / "returns_by_period.csv")
additive_residuals = []
gross_product_residuals = []
corrected = defaultdict(list)
for r in period:
    entry, d0c, d1o, d1c, exit_px = map(float, (r["entry_1000"], r["d0_close"], r["d1_open"], r["d1_1000"], r["exit_price"]))
    net = float(r["net_ret_pct"])
    gross = float(r["gross_ret_pct"])
    fee = float(r["fee_drag_pct"])
    old_parts = [float(r[k]) for k in ("r_d0_after10_pct", "r_overnight_pct", "r_d1_morning_pct", "r_residual_multi_day_pct")]
    additive_residuals.append(sum(old_parts) + fee - net)
    gross_product_residuals.append(float(r["compounded_components_gross_pct"]) - gross)
    new_parts = [
        (d0c - entry) / entry * 100,
        (d1o - d0c) / entry * 100,
        (d1c - d1o) / entry * 100,
        (exit_px - d1c) / entry * 100,
    ]
    for name, value in zip(("d0_after10", "overnight", "d1_morning", "residual"), new_parts):
        corrected[name].append(value)
    corrected["fee"].append(fee)
    corrected["net"].append(net)
    corrected["new_identity_residual"].append(sum(new_parts) + fee - net)
result["b4_reconciliation"] = {
    "rows": len(period),
    "reported_all_reconciled": all(r["reconciled"] == "True" for r in period),
    "max_abs_multiplicative_gross_residual": max(map(abs, gross_product_residuals)),
    "mean_additive_net_residual_current_columns": statistics.mean(additive_residuals),
    "max_abs_additive_net_residual_current_columns": max(map(abs, additive_residuals)),
    "sum_reported_component_means_plus_fee": sum(load_json(A / "summary.json")["mechanism_arms"]["B4_period_decomp"][k] for k in ("mean_comp_r_d0_after10_pct", "mean_comp_r_overnight_pct", "mean_comp_r_d1_morning_pct", "mean_comp_r_residual_multi_day_pct", "mean_comp_fee_drag_pct")),
    "b0_net_mean": stats["trade_weighted"]["mean_pct"],
    "exact_additive_reference_means": {k: statistics.mean(v) for k, v in corrected.items() if k != "new_identity_residual"},
    "max_abs_exact_additive_reference_residual": max(map(abs, corrected["new_identity_residual"])),
}

result["recovery_gate_code_observation"] = {
    "summary_condition_name": "oos_net_mean_above_frozen_threshold",
    "summary_observed_trade_mean": load_json(A / "summary.json")["recovery_gate"]["conditions"][0]["observed_trade_weighted_mean_net_pct"],
    "b0_full_sample_trade_mean": stats["trade_weighted"]["mean_pct"],
    "note": "The observed value is the full-sample B0 statistic, not a held-out OOS statistic.",
}

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({
    "output": str(OUT),
    "core_artifacts_all_identical": all(v["identical"] for v in result["artifact_compare"].values()),
    "mean_matches": result["trades"]["mean_matches"],
    "ci_matches": [result["trades"]["trade_ci_matches"], result["trades"]["daily_ci_matches"], result["trades"]["block_ci_matches"]],
    "b4_mean_additive_residual": result["b4_reconciliation"]["mean_additive_net_residual_current_columns"],
    "frozen_outside_workspace_count": result["frozen_input"]["outside_workspace_count"],
}, ensure_ascii=True, indent=2))
