from pathlib import Path

root = Path(r"E:\superTrader")
doc = root / "doc/solutions/2026-12-27_回归环境隔离_GM测试导入与当日冷缓存_修复任务书_DeepSeek.md"
text = doc.read_text(encoding="utf-8")
checks = {
    "document_exists": doc.is_file(),
    "code_fences_balanced": text.count("```") % 2 == 0,
    "gm_target_test": "tests.phase3.test_gm_main_sector_rotation" in text,
    "cold_then_hot": "冷启动首轮" in text and "热启动第二轮" in text,
    "cold_pass_not_warm_pass": "预热后通过不等于冷启动隔离已修复" in text,
    "zero_production_writes": "created/deleted/modified` 均为 0" in text,
    "baseline_frozen": "不修改 `scripts/run_regression.py` 的 `BASELINE`" in text,
    "guard_exemptions_frozen": "不修改 `core/data_kernel/test_isolation.py`" in text,
    "no_git": "不得提交或推送 Git" in text,
    "no_orders": "不得执行真实或模拟委托" in text,
    "no_dependency_install": "不通过把真实 SDK 安装进托管 Python" in text,
    "cold_cache_script": "scripts/experiment/regression_cold_cache_isolation_20261227.py" in text,
    "deepseek_report": "doc/solutions/2026-12-27_回归环境隔离_整改结果与验收.md" in text,
    "fast_command": "python scripts/run_regression.py --fast" in text,
    "full_command": "python scripts/run_regression.py" in text,
    "fix2_signoff_relation": "BLOCKED_ENVIRONMENT" in text and "本任务与 FIX2 的签收关系" in text,
}
for rel in [
    "tests/phase3/test_gm_main_sector_rotation.py",
    "tests/phase3/gm_main_hook_driver.py",
    "tests/phase3/test_pb_position_structure.py",
    "tests/phase3/test_tag_batch_speed.py",
    "tests/phase3/test_sector_rank_consistency.py",
    "core/data_kernel/test_isolation.py",
    "scripts/run_regression.py",
]:
    checks[f"path_{rel}"] = (root / rel).is_file() and rel in text
failed = [name for name, ok in checks.items() if not ok]
print(f"taskbook={doc}")
print(f"checks={len(checks)} passed={len(checks)-len(failed)} failed={len(failed)}")
for name in failed:
    print(f"FAIL {name}")
if failed:
    raise SystemExit(1)
print("PASS task book paths, commands, boundaries and code fences")
