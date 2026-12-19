# -*- coding: utf-8 -*-
"""OSC_ORF-1 阶段 A 确定性修复的 Kimi 独立验收。

复用 Kimi 自己的原始数据重建器，不导入任何被验核心或执行脚本。
额外核对原现场保留、研究产物零漂移和四个修复后现场逐字节一致。
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.experiment import verify_osc_orf_1_phase_a_acceptance as independent
ORIGINAL = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218"
FIXED = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218_fixed"
REPLAY1 = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218_fixed_replay1"
REPLAY2 = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218_fixed_replay2"
KIMI_REPLAY = ROOT / "t_io/validation/osc_orf_1_phase_a_20261218_fixed_kimi_replay"
OUT = ROOT / "t_io/validation/osc_orf_1_phase_a_fixed_kimi"
ORIGINAL_DIGEST = "85b0115d7f67050d80d118d7b3d75097b2d67c567ef8674b4d732b2ebaac9b4c"
FIXED_DIGEST = "850cc0a2429f8364a297d213f1db7f16287542d84254de34d66838ea8cd5cfc6"
UNCHANGED_12 = (
    "orf_event_labels.csv", "control_members.csv", "matched_event_controls.csv",
    "label_coverage.csv", "daily_statistics.csv", "block_statistics.csv",
    "subgroup_statistics.csv", "feature_label_causality_audit.csv", "config.json",
    "train_decision.json", "validation_confirmation.json", "experiments.jsonl",
)
ALLOWED_CHANGED = {"decision.md", "deterministic_digest.txt", "input_manifest.json", "summary.json"}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tree(path):
    path = Path(path)
    return {item.name: sha256(item) for item in sorted(path.iterdir()) if item.is_file()}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def without(payload, fields):
    return {key: value for key, value in payload.items() if key not in fields}


def main():
    # 先从原始 overlay 独立重建标签、对照和统计，并比较 FIXED 与 Kimi 新重放。
    independent.FORMAL = FIXED
    independent.REPLAY = KIMI_REPLAY
    independent.OUT = OUT
    independent.main()
    acceptance_path = OUT / "acceptance_summary.json"
    result = load(acceptance_path)

    original_tree = tree(ORIGINAL)
    fixed_tree = tree(FIXED)
    replay1_tree = tree(REPLAY1)
    replay2_tree = tree(REPLAY2)
    kimi_tree = tree(KIMI_REPLAY)
    all_trees = {
        "fixed": fixed_tree, "deepseek_replay1": replay1_tree,
        "deepseek_replay2": replay2_tree, "kimi_replay": kimi_tree,
    }
    same_names = all(set(value) == set(fixed_tree) for value in all_trees.values())
    four_way_mismatches = {
        name: {site: hashes.get(name) for site, hashes in all_trees.items()}
        for name in sorted(set(fixed_tree))
        if len({hashes.get(name) for hashes in all_trees.values()}) != 1
    }
    four_way_pass = bool(len(fixed_tree) == 16 and same_names and not four_way_mismatches)

    original_changed = sorted(name for name in set(original_tree) | set(fixed_tree)
                              if original_tree.get(name) != fixed_tree.get(name))
    unchanged_12_pass = all(original_tree.get(name) == fixed_tree.get(name)
                            for name in UNCHANGED_12)
    changed_scope_pass = set(original_changed) == ALLOWED_CHANGED
    original_preserved = bool(
        (ORIGINAL / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
        == ORIGINAL_DIGEST
        and original_tree.get("train_decision.json")
        == "4c118634643b3aaad4a8427df64ff416b99d626e16a5087183f7c2535c3048aa"
    )
    fixed_digests = {
        site: (path / "deterministic_digest.txt").read_text(encoding="utf-8").strip()
        for site, path in (("fixed", FIXED), ("deepseek_replay1", REPLAY1),
                           ("deepseek_replay2", REPLAY2), ("kimi_replay", KIMI_REPLAY))
    }
    digest_pass = all(value == FIXED_DIGEST for value in fixed_digests.values())

    original_manifest = load(ORIGINAL / "input_manifest.json")
    fixed_manifest = load(FIXED / "input_manifest.json")
    manifest_inputs_unchanged = without(original_manifest, {"code_files"}) == without(
        fixed_manifest, {"code_files"})
    original_summary = load(ORIGINAL / "summary.json")
    fixed_summary = load(FIXED / "summary.json")
    summary_semantics_unchanged = without(
        original_summary, {"artifact_hashes", "code_files", "deterministic_digest"}
    ) == without(fixed_summary, {"artifact_hashes", "code_files", "deterministic_digest"})
    current_code_hashes = {row["path"]: row["sha256"] for row in fixed_summary["code_files"]}
    current_code_actual = {rel: sha256(ROOT / rel) for rel in current_code_hashes}
    code_identity_pass = current_code_hashes == current_code_actual
    stage0_code_unchanged = current_code_actual.get("core/osc_orf_1.py") == (
        "586ac0c4cfc4334a3b4df3a3bee1972a473de91a269daba64ba5f5c9e7efbf95")

    fix_checks = {
        "independent_recalculation_accepted": result.get("verdict") == "ACCEPT_TRAIN_DISCOVERY_NEGATIVE",
        "original_site_preserved": original_preserved,
        "original_12_research_artifacts_byte_identical": unchanged_12_pass,
        "original_changed_scope_exactly_four_allowed_files": changed_scope_pass,
        "input_manifest_except_code_identity_unchanged": manifest_inputs_unchanged,
        "summary_except_hashes_and_digest_unchanged": summary_semantics_unchanged,
        "current_code_matches_manifest": code_identity_pass,
        "stage0_code_unchanged": stage0_code_unchanged,
        "four_fixed_sites_16_files_byte_identical": four_way_pass,
        "four_fixed_sites_digest_identical": digest_pass,
        "no_train_freeze": not any((path / "train_freeze.json").exists()
                                   for path in (FIXED, REPLAY1, REPLAY2, KIMI_REPLAY)),
    }
    result["deterministic_fix_acceptance"] = {
        "checks": fix_checks,
        "original_changed_files": original_changed,
        "fixed_digests": fixed_digests,
        "four_way_mismatches": four_way_mismatches,
        "site_file_counts": {site: len(hashes) for site, hashes in all_trees.items()},
        "site_hashes": all_trees,
        "current_code_hashes": current_code_actual,
    }
    result["verdict"] = ("ACCEPT_TRAIN_DISCOVERY_NEGATIVE"
                         if all(fix_checks.values()) else "FAIL_IMPLEMENTATION")
    result["note"] = (
        "确定性修复通过；接受的是本轮 TRAIN 否定结论，不是策略有效或上线授权。"
        if result["verdict"] == "ACCEPT_TRAIN_DISCOVERY_NEGATIVE"
        else "确定性修复验收仍存在失败项。"
    )
    acceptance_path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True)
                               + "\n", encoding="utf-8")
    print(json.dumps({"verdict": result["verdict"], "fix_checks": fix_checks,
                      "original_changed_files": original_changed,
                      "fixed_digests": fixed_digests,
                      "out": str(acceptance_path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
