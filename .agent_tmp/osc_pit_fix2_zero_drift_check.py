from pathlib import Path
import hashlib
import json

root = Path("E:/superTrader")
base = root / "t_io/validation/osc_pit_rebuild1"
old = base / "run_20261226_fix01_a"
new = base / "run_20261226_fix02_a"

byte_identical_required = [
    "trades.csv",
    "returns_by_period.csv",
    "mechanism_trades.csv",
    "portfolio_daily.csv",
    "portfolio_fills.csv",
    "portfolio_closed_trades.csv",
    "portfolio_no_fill.csv",
    "portfolio_open_positions.csv",
    "execution_sensitivity.csv",
    "portfolio_reconciliation.csv",
]
results = {}
for name in byte_identical_required:
    same = (old / name).read_bytes() == (new / name).read_bytes()
    results[name] = same
    assert same, f"unexpected data drift: {name}"

old_manifest = json.loads((old / "run_manifest.json").read_text(encoding="utf-8"))
new_manifest = json.loads((new / "run_manifest.json").read_text(encoding="utf-8"))
old_code = {Path(x["path"]).name: x["sha256"] for x in old_manifest["code_files"]}
new_code = {Path(x["path"]).name: x["sha256"] for x in new_manifest["code_files"]}
production_names = ["cost_model.py", "decision.py", "executor.py", "prescreen.py", "hooks.py"]
production_same = {name: old_code[name] == new_code[name] for name in production_names}
assert all(production_same.values()), production_same

manifest_path = base / "frozen_inputs/fi-fb6651a54e306a3c/frozen_input_manifest.json"
actual_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
summary = json.loads((new / "summary.json").read_text(encoding="utf-8"))
portfolio = json.loads((new / "portfolio_summary.json").read_text(encoding="utf-8"))
assert actual_hash == summary["input_manifest_sha256"] == portfolio["input_manifest_sha256"]
assert portfolio["input_manifest_sha256_valid"] is True
assert summary["production_change_authorized"] is False
assert summary["production_ready"] is False
assert summary["key_results"]["execution_grade_proxy_ratio"] == 1.0

print(json.dumps({
    "status": "PASS",
    "byte_identical_data_files": results,
    "production_code_hashes_unchanged": production_same,
    "input_manifest_sha256": actual_hash,
    "proxy_ratio": summary["key_results"]["execution_grade_proxy_ratio"],
}, ensure_ascii=False, indent=2))
