# -*- coding: utf-8 -*-
"""GM 参数单源化守卫；使用 unittest，不再依赖未安装的 pytest。

运行：``python -m unittest tests.phase3.test_gm_param_drift -v``。
参数数值的冻结 hash 来自 2026-12-25 重构前生产有效值；调参须单独审批并显式更新。
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.audit_gm_param_drift import (  # noqa: E402
    _jsonable,
    _literal_dict,
    _stable_hash,
    audit_parameters,
)

# 与 osc_full_gm_backtest_strategy.py 相同的生产 hash 口径。
OSC_EFFECTIVE_SHA256_BEFORE = "4ca01aa2ce3d0a0de94ed4f4a55286312d8a8426dc7986e021a9fe8c3770218d"
REGIME_HASHES_BEFORE = {
    # 由改造前 119 项监控有效值/104 项 GM 有效值生成；紧凑 JSON 仅用于稳定指纹。
    "defaults": "82129e4064f748deeb8c49394b57029db7e7555ad6e75ac4d17f2ab2f011fc9b",
    "monitor": "2ebe9f7d50fb40e55d8763f21ff2a62f2b2b984a05a852a7f534b90691694811",
    "gm_regime": "330ddd44e63d9365d393c84cc27c4d282abcf1ec6ea71646907e0da50f6dbf3a",
}


def _production_osc_hash(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


class TestGmParameterSingleSource(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = audit_parameters()

    def test_audit_has_no_errors(self):
        self.assertEqual(self.result["errors"], [])
        self.assertEqual(self.result["legacy_tables"], [])

    def test_osc_effective_values_and_backtest_hash_unchanged(self):
        self.assertEqual(self.result["counts"]["osc"], 37)
        self.assertEqual(_production_osc_hash(self.result["osc"]),
                         OSC_EFFECTIVE_SHA256_BEFORE)
        self.assertEqual(self.result["hashes"]["osc"],
                         _stable_hash(self.result["osc"]))

    def test_regime_effective_values_and_projection_sizes_unchanged(self):
        self.assertEqual(self.result["counts"], {
            "osc": 37, "defaults": 119, "monitor": 106, "gm_regime": 104,
        })
        for key, expected in REGIME_HASHES_BEFORE.items():
            with self.subTest(key=key):
                self.assertEqual(self.result["hashes"][key], expected)

    def test_commission_fallback_is_now_explicit_without_value_change(self):
        self.assertEqual(self.result["commission_ratio"], 0.00015)
        params = _literal_dict(
            ROOT / "execution" / "auto" / "_gm" / "config" / "params.py", "PARAMS")
        self.assertNotIn("commission_rate", params)

    def test_gm_config_loads_with_only_pure_canonical_dependency(self):
        path = ROOT / "execution" / "auto" / "_gm" / "config" / "params.py"
        spec = importlib.util.spec_from_file_location("_gm_params_single_source_test", str(path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual({k: v for k, v in module.PARAMS.items() if k.startswith("osc_")},
                         self.result["osc"])
        self.assertEqual(module.INDEX_REGIME_PARAMS, self.result["gm_regime"])

    def test_canonical_module_has_no_import_or_side_effect(self):
        path = ROOT / "core" / "index_regime_params.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        self.assertFalse([n for n in ast.walk(tree)
                          if isinstance(n, (ast.Import, ast.ImportFrom))])
        forbidden = {"open", "print", "exec", "eval", "__import__"}
        called = {n.func.id for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertFalse(called & forbidden)

    def test_backtest_code_manifest_contains_canonical_module(self):
        source = (ROOT / "scripts" / "osc_full_gm_backtest_run.py").read_text(encoding="utf-8")
        self.assertIn('"core/index_regime_params.py"', source)

    def test_audit_is_deterministic(self):
        self.assertEqual(_jsonable(self.result), _jsonable(audit_parameters()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
