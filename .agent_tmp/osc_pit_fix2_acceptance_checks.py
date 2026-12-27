# -*- coding: utf-8 -*-
"""Independent read-only acceptance checks for OSC-PIT-REBUILD-1-FIX2 (incremental over FIX1)."""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "t_io" / "validation" / "osc_pit_rebuild1"
A = BASE / "run_20261226_fix02_a"
B = BASE / "run_20261226_fix02_b"
OUT = ROOT / ".agent_tmp" / "osc_pit_fix2_acceptance_checks.json"
result = {"checks": {}, "failures": []}


def record(name, passed, **details):
    result["checks"][name] = {"passed": bool(passed), **details}
    if not passed:
        result["failures"].append(name)


def close(a, b, tol=1e-8):
    if a is None or b is None:
        return False
    return math.isclose(float(a), float(b), rel_tol=tol, abs_tol=tol)


def rows(name, base=A):
    with (base / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load(name, base=A):
    return json.loads((base / name).read_text(encoding="utf-8"))


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fnum(row, key):
    value = row.get(key)
    return float(value) if value not in (None, "") else None


def clustered_ci(groups, daily=False, seed=20261226, iterations=4000):
    """Date-cluster bootstrap, implemented independently of research code."""
    dates = sorted(groups)
    if daily:
        values = [statistics.mean(groups[d]) for d in dates]
    else:
        values = [groups[d] for d in dates]
    rng = random.Random(int(seed))
    estimates = []
    for _ in range(iterations):
        picked = rng.choices(range(len(dates)), k=len(dates))
        if daily:
            estimates.append(statistics.mean(values[j] for j in picked))
        else:
            estimates.append(statistics.mean(v for j in picked for v in values[j]))
    estimates.sort()
    return [float(estimates[int(iterations * 0.025)]),
            float(estimates[min(iterations - 1, int(iterations * 0.975))])]


# A/B raw artifact identity and run identity.
ma, mb = load("run_manifest.json"), load("run_manifest.json", B)
ca, cb = load("core_digest.json"), load("core_digest.json", B)
common = sorted(p.name for p in A.iterdir() if p.is_file() and (B / p.name).is_file())
file_differences = [n for n in common if sha(A / n) != sha(B / n)]
record("ab_core_identity", ca == cb and ca.get("core_digest") and
         len(ca["core_digest"]) == 64,
       core_digest=ca.get("core_digest"), raw_byte_differences=file_differences)
record("ab_preregistration_identity", sha(A / "preregistration.json") == sha(B / "preregistration.json") ==
       ca.get("preregistration_sha256"), sha256=sha(A / "preregistration.json"))
record("manifest_code_hashes_current", all(
    Path(x["path"]).is_file() and int(x["size"]) == Path(x["path"]).stat().st_size
    and sha(x["path"]) == x["sha256"] for x in ma.get("code_files", [])),
       n_code_files=len(ma.get("code_files", [])))
record("manifest_ab_inputs_and_git_equal",
       ma.get("inputs") == mb.get("inputs") and ma.get("code_files") == mb.get("code_files")
       and ma.get("git") == mb.get("git") and ma.get("config") == mb.get("config"),
       a_run=ma.get("run_id"), b_run=mb.get("run_id"))

# Verify every actual manifest input and its path boundary.
input_errors = []
outside_inputs = []
for rec in ma.get("inputs", []):
    p = Path(rec["path"])
    try:
        p.resolve().relative_to(ROOT.resolve())
    except ValueError:
        outside_inputs.append(str(p))
    if not p.is_file() or p.stat().st_size != int(rec["size"]) or sha(p) != rec["sha256"]:
        input_errors.append(str(p))
record("run_inputs_hash_and_workspace_boundary", not input_errors and not outside_inputs,
       n_inputs=len(ma.get("inputs", [])), hash_errors=input_errors[:20],
       outside_workspace=outside_inputs[:20])

# Verify the complete frozen directory and independently reconstruct content digest.
fm_path = A / "frozen_input_manifest.json"
fm = load("frozen_input_manifest.json")
frozen = Path(fm["workspace_root"])
frozen_errors = []
frozen_bytes = 0
digest_rows = []
for rec in fm.get("files", []):
    rel = rec["rel"]
    p = frozen / rel
    wp = Path(rec["workspace_path"])
    try:
        p.resolve().relative_to(ROOT.resolve())
        wp.resolve().relative_to(frozen.resolve())
    except ValueError:
        frozen_errors.append({"rel": rel, "error": "outside_boundary"})
        continue
    if p != wp or not p.is_file():
        frozen_errors.append({"rel": rel, "error": "missing_or_path_mismatch"})
        continue
    size = p.stat().st_size
    frozen_bytes += size
    digest = sha(p)
    if size != int(rec["size"]) or digest != rec["sha256"]:
        frozen_errors.append({"rel": rel, "error": "size_or_sha256"})
    digest_rows.append([rel, size, digest])
canonical = json.dumps(sorted(digest_rows), ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")).encode("utf-8")
content_digest = hashlib.sha256(canonical).hexdigest()
actual_files = sorted(p for p in frozen.rglob("*") if p.is_file()
                      and p.name != "frozen_input_manifest.json")
record("frozen_inputs_full_hash_and_digest",
       not frozen_errors and len(actual_files) == int(fm["file_count"]) == len(digest_rows)
       and frozen_bytes == int(fm["total_bytes"]) and content_digest == fm["content_digest"]
       and fm["frozen_input_id"] == "fi-" + content_digest[:16]
       and frozen.resolve() == (BASE / "frozen_inputs" / fm["frozen_input_id"]).resolve(),
       file_count=len(actual_files), total_bytes=frozen_bytes,
       content_digest=content_digest, errors=frozen_errors[:20])

# B4 independent price algebra and per-trade additive reconciliation.
b4 = rows("returns_by_period.csv")
calendar = [r["date"] for r in rows("portfolio_daily.csv")]
next_day = {d: calendar[i + 1] for i, d in enumerate(calendar[:-1])}
components = ["contrib_d0_after10_pct", "contrib_overnight_pct",
              "contrib_d1_morning_pct", "contrib_residual_pct", "fee_drag_pct"]
formula_errors = []
residuals = []
for r in b4:
    e, c0, o1, m1, x = [fnum(r, k) for k in
                        ("entry_1000", "d0_close", "d1_open", "d1_1000", "exit_price")]
    expected = [(c0 - e) / e * 100, (o1 - c0) / e * 100, (m1 - o1) / e * 100]
    is_d1_pop = r["exit_reason"] == "pop_sell" and r["exit_date"] == next_day.get(r["date"])
    expected.append(0.0 if is_d1_pop else (x - m1) / e * 100)
    gross = (x / e - 1) * 100
    net = fnum(r, "net_ret_pct")
    expected.append(net - gross)
    actual = [fnum(r, k) for k in components]
    if any(not close(a, b, 1e-10) for a, b in zip(actual, expected)) or not close(gross, fnum(r, "gross_ret_pct"), 1e-10):
        formula_errors.append({"date": r["date"], "code": r["code"]})
    residual = sum(actual) - net
    residuals.append(residual)
    if abs(residual) > 1e-7 or not close(residual, fnum(r, "additive_net_residual_pct"), 1e-8):
        formula_errors.append({"date": r["date"], "code": r["code"], "residual": residual})
means = {k: statistics.mean(fnum(r, k) for r in b4) for k in components}
record("f1_b4_price_formula_and_additive_reconciliation", len(b4) == 242 and not formula_errors,
       n=len(b4), max_abs_additive_residual_pct=max(map(abs, residuals)),
       mean_additive_residual_pct=statistics.mean(residuals), component_means_pct=means,
       sum_component_means_pct=sum(means.values()), errors=formula_errors[:10])

# B0/B1 paired statuses, return differences and independent bootstrap CIs.
mech = rows("mechanism_trades.csv")
by_arm = defaultdict(list)
for r in mech:
    by_arm[r["arm_id"]].append(r)
b0 = {(r["date"], r["code"]): r for r in by_arm["B0_baseline"]}
b1 = {(r["date"], r["code"]): r for r in by_arm["B1_fixed_d1_1000"]}
paired = load("paired_mechanism_stats.json")
keys = set(b0) | set(b1)
transitions = Counter((b0[k]["status"], b1[k]["status"]) for k in keys)
common_keys = sorted(k for k in keys if b0[k]["status"] == b1[k]["status"] == "resolved")
diffs = [fnum(b1[k], "ret_net_pct") - fnum(b0[k], "ret_net_pct") for k in common_keys]
groups = defaultdict(list)
for k, d in zip(common_keys, diffs):
    groups[k[0]].append(d)
ci = clustered_ci(groups)
daily_ci = clustered_ci(groups, daily=True)
daily_values = [statistics.mean(groups[d]) for d in sorted(groups)]
non_common = [k for k in sorted(keys) if (b0[k]["status"] == "resolved") != (b1[k]["status"] == "resolved")]
record("f2_b1_key_status_and_pairing",
       len(b0) == len(b1) == len(by_arm["B0_baseline"]) == len(by_arm["B1_fixed_d1_1000"]) == 380
       and set(b0) == set(b1) and len(common_keys) == 242
       and sum(1 for k in keys if b0[k]["status"] == "resolved" and b1[k]["status"] != "resolved") == 0
       and sum(1 for k in keys if b1[k]["status"] == "resolved" and b0[k]["status"] != "resolved") == 3
       and sum(1 for k in keys if b0[k]["status"] != "resolved" and b1[k]["status"] != "resolved") == 135
       and all(b0[k]["entry"] == b1[k]["entry"] for k in keys),
       transition_matrix={f"{a}->{b}": n for (a, b), n in sorted(transitions.items())},
       common_resolved=len(common_keys), non_common_keys=non_common,
       all_b0_b1_entry_prices_match=all(b0[k]["entry"] == b1[k]["entry"] for k in keys))
pp = paired["paired_primary"]
pd = paired["paired_daily_equal_sensitivity"]
record("f2_b1_independent_paired_statistics_and_ci",
       close(statistics.mean(diffs), pp["mean_pct"], 1e-10)
       and close(statistics.median(diffs), pp["median_pct"], 1e-10)
       and close(statistics.stdev(diffs), pp["std_pct"], 1e-10)
       and np.allclose(ci, pp["ci95"], rtol=1e-10, atol=1e-10)
       and close(statistics.mean(daily_values), pd["mean_pct"], 1e-10)
       and np.allclose(daily_ci, pd["ci95"], rtol=1e-10, atol=1e-10),
       n=len(diffs), n_dates=len(groups), mean_pct=statistics.mean(diffs),
       median_pct=statistics.median(diffs), std_pct=statistics.stdev(diffs), ci95=ci,
       daily_equal_mean_pct=statistics.mean(daily_values), daily_equal_ci95=daily_ci)

# Every B0-B3 arm: counts, resolved-only moments and non-resolved NA semantics.
arm_summary = {r["arm"]: r for r in rows("mechanism_results.csv")}
arm_results = {}
arm_ok = True
for arm, rr in sorted(by_arm.items()):
    sm = arm_summary[arm]
    resolved = [r for r in rr if r["status"] == "resolved"]
    returns = [fnum(r, "ret_net_pct") for r in resolved]
    counts = Counter(r["status"] for r in rr)
    non_resolved_values = [r for r in rr if r["status"] != "resolved" and r["ret_net_pct"] != ""]
    checks = [len(rr) == int(sm["n_selected"]), len(resolved) == int(sm["n_resolved"]),
              counts["open_censored"] == int(sm["n_open_censored"]),
              counts["missing_data"] == int(sm["n_missing_data"]),
              counts["no_fill"] == int(sm["n_no_fill"]),
              close(statistics.mean(returns), sm["trade_weighted_mean_net_pct"], 1e-10),
              close(statistics.median(returns), sm["trade_weighted_median_net_pct"], 1e-10),
              close(sum(x > 0 for x in returns) / len(returns) * 100, sm["win_rate_pct"], 1e-10),
              not non_resolved_values]
    arm_ok = arm_ok and all(checks)
    arm_results[arm] = {"passed": all(checks), "n": len(rr), "status_counts": dict(counts),
                        "resolved_mean_pct": statistics.mean(returns),
                        "non_resolved_with_return": len(non_resolved_values)}
record("f5_mechanism_arm_details_recompute_summaries", arm_ok, arms=arm_results)
trades = rows("trades.csv")
trade_map = {(r["date"], r["code"]): r for r in trades}
b0_match = len(trade_map) == len(b0) == 380 and all(
    trade_map[k]["status"] == b0[k]["status"] and
    ((trade_map[k]["ret_net_pct"] == "" and b0[k]["ret_net_pct"] == "") or
     close(trade_map[k]["ret_net_pct"], b0[k]["ret_net_pct"], 1e-12)) for k in b0)
record("f5_b0_matches_main_trades", b0_match, n_main=len(trades), n_b0=len(b0))

# Portfolio replay from fills; daily equity/drawdown and closed/open/no-fill audits.
ps = load("portfolio_summary.json")
daily = rows("portfolio_daily.csv")
fills = sorted(rows("portfolio_fills.csv"), key=lambda r: int(r["seq"]))
closed = rows("portfolio_closed_trades.csv")
nofill = rows("portfolio_no_fill.csv")
opens = rows("portfolio_open_positions.csv")
equity_errors = [r["date"] for r in daily if not close(fnum(r, "cash") + fnum(r, "market_value"),
                                                      fnum(r, "equity"), 1e-9)]
equities = [fnum(r, "equity") for r in daily]
peak = equities[0]
mdd = 0.0
for value in equities:
    peak = max(peak, value)
    mdd = min(mdd, (value / peak - 1) * 100)
realized = sum(fnum(r, "pnl_yuan") for r in closed)
unrealized = sum(fnum(r, "unrealized_pnl_yuan") for r in opens)
fees = sum(fnum(r, "fee") for r in fills)
record("f5_portfolio_daily_summary_recompute",
       not equity_errors and close(equities[-1], ps["final_equity"], 1e-9)
       and close(fnum(daily[-1], "cash"), ps["final_cash"], 1e-9)
       and close((equities[-1] / ps["initial_cash"] - 1) * 100, ps["total_return_pct"], 1e-9)
       and close(mdd, ps["max_drawdown_pct"], 1e-9)
       and close(ps["initial_cash"] + realized + unrealized, ps["final_equity"], 1e-8)
       and close(realized, ps["realized_pnl_yuan"], 1e-8)
       and close(unrealized, ps["unrealized_pnl_yuan"], 1e-8)
       and close(fees, ps["total_fees_yuan"], 1e-8),
       equity_errors=equity_errors, final_equity=equities[-1],
       total_return_pct=(equities[-1] / ps["initial_cash"] - 1) * 100,
       max_drawdown_pct=mdd, realized_pnl_yuan=realized, unrealized_pnl_yuan=unrealized,
       total_fees_yuan=fees)

cash = ps["initial_cash"]
positions = Counter()
cash_errors = []
position_errors = []
constraint_errors = []
fee_errors = []
for r in fills:
    code, side = r["code"], r["side"]
    qty = int(r["qty"])
    notional = fnum(r, "notional")
    fee = fnum(r, "fee")
    expected_fee = max(5.0, notional * 0.0000854) + notional * 0.00001
    if side == "SELL":
        expected_fee += notional * 0.0005
    if not close(fee, expected_fee, 1e-8):
        fee_errors.append(r["seq"])
    if qty <= 0 or qty % 100:
        constraint_errors.append({"seq": r["seq"], "error": "lot"})
    if side == "BUY":
        if positions[code] != 0:
            constraint_errors.append({"seq": r["seq"], "error": "pyramiding"})
        if qty * fnum(r, "price_ref") > 100000.0 + 1e-6:
            constraint_errors.append({"seq": r["seq"], "error": "single_budget"})
        cash -= notional + fee
        positions[code] += qty
    else:
        if positions[code] != qty:
            constraint_errors.append({"seq": r["seq"], "error": "sell_not_full_position"})
        cash += notional - fee
        positions[code] -= qty
    if cash < -1e-6:
        constraint_errors.append({"seq": r["seq"], "error": "negative_cash"})
    if positions[code] != int(r["position_qty_after"]):
        position_errors.append(r["seq"])
    if not close(cash, fnum(r, "cash_after"), 1e-8):
        cash_errors.append({"seq": r["seq"], "expected": cash, "observed": fnum(r, "cash_after")})
for day in daily:
    day_notional = sum(fnum(r, "notional") for r in fills if r["date"] == day["date"] and r["side"] == "BUY")
    if day_notional > 400000.0 + 1e-6:
        constraint_errors.append({"date": day["date"], "error": "daily_budget"})
record("f5_portfolio_fill_cash_position_constraints_replay",
       not cash_errors and not position_errors and not constraint_errors and not fee_errors
       and close(cash, ps["final_cash"], 1e-8),
       n_fills=len(fills), final_cash=cash, cash_errors=cash_errors[:10],
       position_errors=position_errors[:10], constraint_errors=constraint_errors[:10],
       fee_errors=fee_errors[:10], final_positions={k: v for k, v in positions.items() if v})

closed_errors = []
for r in closed:
    expected_pnl = fnum(r, "sell_notional") - fnum(r, "sell_fee") - fnum(r, "buy_notional") - fnum(r, "buy_fee")
    if not close(expected_pnl, fnum(r, "pnl_yuan"), 1e-8) or not close(expected_pnl / fnum(r, "buy_notional") * 100,
                                                                    fnum(r, "ret_net_pct"), 1e-8):
        closed_errors.append(r["code"])
    if not r["exit_date"] > r["entry_date"]:
        closed_errors.append({"code": r["code"], "error": "T1"})
open_errors = [r["code"] for r in opens if not close(
    fnum(r, "qty") * fnum(r, "last_close") - fnum(r, "cost_gross") - fnum(r, "entry_fee"),
    fnum(r, "unrealized_pnl_yuan"), 1e-8)]
opp = [fnum(r, "opportunity_cost_ret_pct") for r in nofill if r["opportunity_cost_ret_pct"] != ""]
reason_counts = Counter(r["reason"] for r in nofill)
record("f5_closed_open_nofill_details_recompute",
       not closed_errors and not open_errors and len(closed) == ps["n_closed_trades"] == 221
       and len(nofill) == ps["no_fill_count"] == 156 and len(opens) == ps["n_open_positions"] == 3
       and reason_counts == Counter(ps["no_fill_reason_counts"])
       and len(opp) == ps["opportunity_cost_n"]
       and close(statistics.mean(opp), ps["opportunity_cost_mean_counterfactual_ret_pct"], 1e-8),
       closed_errors=closed_errors[:10], open_errors=open_errors,
       counts={"fills": len(fills), "closed": len(closed), "no_fill": len(nofill), "open": len(opens)},
       no_fill_reason_counts=dict(reason_counts), opportunity_cost_n=len(opp),
       opportunity_cost_mean_pct=statistics.mean(opp))
recon = rows("portfolio_reconciliation.csv")
scopes = Counter(r["scope"] for r in recon)
account_gap = next((fnum(r, "difference") for r in recon
                    if r["check"] == "cumulative_equity_change_vs_ledger_pnl"), None)
record("f5_reconciliation_scopes_and_exact_return_gate",
       len(scopes) >= 2 and account_gap is not None and abs(account_gap) > 1e-6
       and load("statistics.json")["account_reconciliation"]["osc_exact_return_allowed"] is False
       and load("statistics.json")["account_reconciliation"]["osc_exact_return_reported"] is False,
       scopes=dict(scopes), account_unreconciled_gap_yuan=account_gap)
import re as _re
_sha_re = _re.compile(r"^[0-9a-f]{64}$")
_frozen_actual_manifest = BASE / "frozen_inputs" / "fi-fb6651a54e306a3c" / "frozen_input_manifest.json"
_expected_manifest_sha = sha(_frozen_actual_manifest)
_pss = {}
for _rid, _dir in (("a", A), ("b", B)):
    _psj = load("portfolio_summary.json", _dir)
    _fmj = load("frozen_input_manifest.json", _dir)
    _run_manifest_ps = load("run_manifest.json", _dir)
    _val = _psj.get("input_manifest_sha256")
    _pss[_rid] = {
        "input_manifest_sha256": _val,
        "valid_format": isinstance(_val, str) and bool(_sha_re.match(_val)),
        "matches_run_frozen_manifest_file": _val == sha(_dir / "frozen_input_manifest.json"),
        "matches_workspace_frozen_manifest_file": _val == _expected_manifest_sha,
        "input_manifest_sha256_valid_flag": _psj.get("input_manifest_sha256_valid"),
        "summary_input_manifest_sha256": load("summary.json", _dir).get("input_manifest_sha256"),
        "run_manifest_parent_revision": _run_manifest_ps.get("parent_revision"),
        "parent_revision_expected": _run_manifest_ps.get("parent_revision") == "run_20261226_fix01_a",
        "final_status": load("summary.json", _dir).get("final_status"),
        "version_id": _run_manifest_ps.get("version_id"),
        "frozen_input_info_manifest_sha256": (load("summary.json", _dir).get("frozen_input_info") or {}).get("manifest_sha256"),
    }
record("f5_portfolio_summary_input_manifest_hash_present",
       all(v["valid_format"] and v["matches_run_frozen_manifest_file"]
           and v["matches_workspace_frozen_manifest_file"]
           and v["input_manifest_sha256_valid_flag"] is True
           and v["summary_input_manifest_sha256"] == v["input_manifest_sha256"]
           and v["frozen_input_info_manifest_sha256"] == v["input_manifest_sha256"]
           and v["parent_revision_expected"]
           and v["version_id"] == "osc-pit-rebuild-1-fix2-v1"
           and v["final_status"] == "RESEARCH_REBUILD_READY_FOR_OWNER_REVIEW"
           for v in _pss.values()),
       expected_manifest_sha256=_expected_manifest_sha, reference_manifest_sha256=
       "7c452fe61573579bc69c17c6b2dec430e9976f59bd422e6ec8104d5637180f0c",
       expected_matches_reference=_expected_manifest_sha ==
       "7c452fe61573579bc69c17c6b2dec430e9976f59bd422e6ec8104d5637180f0c",
       observed=_pss)

# F3: artifact-level gates (synthetic branches are exercised by the target tests).
gate = load("recovery_gate.json")
conds = {r["condition"]: r for r in gate["conditions"]}
record("f3_oos_na_and_all_estimands_checked",
       conds["oos_net_mean_above_frozen_threshold"]["passed"] is False
       and conds["oos_net_mean_above_frozen_threshold"]["observed"] is None
       and conds["oos_net_mean_above_frozen_threshold"]["na_reason"] == "confirmatory_oos_not_available"
       and len(conds["portfolio_estimand_ci95_lower_gt_zero"]["requirements"]) == 3
       and conds["portfolio_estimand_ci95_lower_gt_zero"]["passed"] is False
       and gate["all_conditions_passed"] == all(r["passed"] for r in gate["conditions"]),
       oos=conds["oos_net_mean_above_frozen_threshold"],
       portfolio_ci=conds["portfolio_estimand_ci95_lower_gt_zero"])
record("f3_no_production_or_canary_authorization",
       gate["recovery_eligible"] is False and gate["production_change_authorized"] is False
       and gate["canary_not_authorized"] is True and gate["production_ready"] is False
       and ma["production_change_authorized"] is False and ma["production_ready"] is False,
       recovery_eligible=gate["recovery_eligible"], production_ready=gate["production_ready"])

# F6: source-stratified B0 details and sensitivity arithmetic/labels.
oos = load("oos_results.json")
pool_results = {}
pool_ok = True
for source, expected in oos["by_pool_source_full_sample"].items():
    rr = [r for r in trades if r["pool_source"] == source]
    resolved = [r for r in rr if r["status"] == "resolved"]
    returns = [fnum(r, "ret_net_pct") for r in resolved]
    counts = Counter(r["status"] for r in rr)
    checks = [len(rr) == expected["selected"], len(resolved) == expected["resolved"],
              counts["no_fill"] == expected["no_fill"], counts["missing_data"] == expected["missing_data"],
              counts["open_censored"] == expected["open_censored"],
              close(statistics.mean(returns), expected["trade_weighted_mean_net_pct"], 1e-10)]
    pool_ok = pool_ok and all(checks)
    pool_results[source] = {"passed": all(checks), "selected": len(rr), **dict(counts),
                            "mean_pct": statistics.mean(returns)}
record("f6_pool_source_details_recompute", pool_ok and len(pool_results) == 2, pools=pool_results)
required_lineage = ["pool_source", "price_pit_pass", "universe_pit_pass", "universe_source_path",
                    "universe_source_sha256", "universe_visible_time", "universe_na_reason",
                    "watchlist_source_path", "watchlist_sha256", "board_map_source_path", "board_map_sha256"]
lineage_ok = all(all(k in r for k in required_lineage) for r in trades)
reconstructed = [r for r in trades if r["pool_source"] == "current_universe_reconstructed"]
lineage_ok = lineage_ok and all(r["price_pit_pass"] == "True" and r["universe_pit_pass"] == "False"
                                and r["universe_visible_time"] == "NA" and r["universe_na_reason"]
                                and r["watchlist_sha256"] and r["board_map_sha256"] for r in reconstructed)
record("f6_universe_lineage_and_na_reasons", lineage_ok, required_fields=required_lineage,
       reconstructed_n=len(reconstructed))
sens = {r["scenario"]: r for r in rows("execution_sensitivity.csv")}
s0, s1 = sens["S0"], sens["S1"]
record("f6_execution_sensitivity_arithmetic_and_proxy_labels",
       int(s0["n_no_fill"]) == 122 and int(s1["n_no_fill"]) == 1
       and int(s1["n_flipped_from_no_fill"]) == 121 and int(s1["n_one_price_still_no_fill"]) == 1
       and close(fnum(s1, "trade_weighted_mean_net_pct") - fnum(s0, "trade_weighted_mean_net_pct"),
                 fnum(s1, "delta_trade_weighted_mean_pct_vs_S0"), 1e-9)
       and close(fnum(s1, "portfolio_total_return_pct") - fnum(s0, "portfolio_total_return_pct"),
                 fnum(s1, "delta_portfolio_total_return_pct_vs_S0"), 1e-9)
       and "假设" in s1["note"] and "不是真实可成交" in s1["note"],
       S0={k: s0[k] for k in ("n_selected", "n_no_fill", "n_resolved", "trade_weighted_mean_net_pct",
                              "portfolio_total_return_pct", "portfolio_max_drawdown_pct")},
       S1={k: s1[k] for k in ("n_selected", "n_no_fill", "n_resolved", "trade_weighted_mean_net_pct",
                              "trade_weighted_ci95_low", "trade_weighted_ci95_high",
                              "portfolio_total_return_pct", "portfolio_max_drawdown_pct", "note")})

result["summary"] = {"n_checks": len(result["checks"]), "n_failures": len(result["failures"]),
                     "failed_checks": result["failures"]}
OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
print(json.dumps(result["summary"], ensure_ascii=False))
for name, check in result["checks"].items():
    print(("PASS" if check["passed"] else "FAIL") + " " + name)
print("result=" + str(OUT))
raise SystemExit(1 if result["failures"] else 0)
