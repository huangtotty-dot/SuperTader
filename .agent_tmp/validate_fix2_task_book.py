from pathlib import Path
import hashlib

root = Path("E:/superTrader")
p = root / "doc/research/2026-12-26_OSC-PIT-REBUILD-1-FIX2_增量验收整改任务书_DeepSeek.md"
s = p.read_text(encoding="utf-8")
manifest = root / "t_io/validation/osc_pit_rebuild1/frozen_inputs/fi-fb6651a54e306a3c/frozen_input_manifest.json"
expected = hashlib.sha256(manifest.read_bytes()).hexdigest()
required = [
    "F5.1：修复组合输入 Manifest 哈希血缘",
    "F7.1：修复结构预取测试夹具并闭合全量回归",
    expected,
    "python scripts/run_regression.py --fast",
    "python scripts/run_regression.py",
    "python -m unittest tests.phase3.test_struct_prefetch_equivalence -v",
    "production_change_authorized=false",
    "未修改回归基线",
]
missing = [item for item in required if item not in s]
forbidden = [item for item in ("E:/06_T/", "E:\\06_T\\", "production_change_authorized=true") if item in s]
assert not missing, missing
assert not forbidden, forbidden
assert s.count("```") % 2 == 0, "unclosed code fence"
print("task_book_validation=PASS")
print(f"bytes={p.stat().st_size}")
print(f"lines={len(s.splitlines())}")
print("manifest_hash_reference=PASS")
