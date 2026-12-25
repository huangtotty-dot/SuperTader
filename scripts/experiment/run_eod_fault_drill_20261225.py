"""正式 EOD 故障演练与只读验收；不切换读端、不退役旧写者。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.data_kernel.contracts import canonical_json, sha256_bytes
from core.data_kernel.parallel import ParallelStore


def tree_hash(base: Path, exclude_parallel=False) -> str:
    h = hashlib.sha256()
    if not base.exists():
        return h.hexdigest()
    for fp in sorted(p for p in base.rglob("*") if p.is_file()):
        rel = fp.relative_to(base)
        if exclude_parallel and rel.parts and rel.parts[0] == "parallel":
            continue
        h.update(rel.as_posix().encode("utf-8"))
        h.update(b"\0")
        h.update(fp.read_bytes())
    return h.hexdigest()


def main():
    store = ParallelStore(ROOT)
    scopes = {
        "eod_research_outputs": (ROOT / "t_io/validation/eod_research_chain", False),
        "production_state": (ROOT / "t_io/state/weak_strong_book", False),
        "snapshot_control_excluding_parallel": (ROOT / "t_io/data_control", True),
    }
    before = {name: tree_hash(path, exclude) for name, (path, exclude) in scopes.items()}
    work = store.control / "work"
    temp_before = sorted(p.name for p in work.glob("parallel-drill-*")) if work.exists() else []
    drill = store.run_fault_drill("eod.research", "2026-12-25")
    loaded = store.load_current_drill("eod.research")
    after = {name: tree_hash(path, exclude) for name, (path, exclude) in scopes.items()}
    temp_after = sorted(p.name for p in work.glob("parallel-drill-*")) if work.exists() else []

    pointer_fp = store.control / "current_drills" / "eod.research.json"
    pointer = json.loads(pointer_fp.read_text(encoding="utf-8"))
    payload_fp = store.control / "drills" / "eod.research" / f"{pointer['drill_id']}.json"
    payload = json.loads(payload_fp.read_text(encoding="utf-8"))
    pointer_ok = (pointer.get("drill_id") == drill["drill_id"]
                  and payload.get("drill_id") == drill["drill_id"]
                  and pointer.get("path") == payload_fp.relative_to(ROOT).as_posix()
                  and pointer.get("sha256") == sha256_bytes(
                      canonical_json(payload).encode("utf-8")))
    parallel = store.evaluate_parallel("eod.research")
    cutover = store.evaluate_cutover("eod.research")
    retirement = store.evaluate_retirement("eod.research", None)
    result = {
        "drill_id": drill["drill_id"], "passed": drill["passed"],
        "checks": drill["checks"], "loaded_matches_returned": loaded == drill,
        "pointer_ok": pointer_ok,
        "payload_file_sha256": hashlib.sha256(payload_fp.read_bytes()).hexdigest(),
        "production_hashes_unchanged": before == after,
        "production_hashes": after,
        "temporary_roots_cleaned": temp_after == temp_before,
        "parallel": {"qualified_day_count": parallel["qualified_day_count"],
                     "required_trading_days": parallel["required_trading_days"],
                     "current_days": parallel["current_days"],
                     "parallel_ready": parallel["parallel_ready"],
                     "reasons": parallel["reasons"]},
        "cutover_ready": cutover["cutover_ready"], "cutover_reasons": cutover["reasons"],
        "retirement_ready": retirement["retirement_ready"],
        "retirement_reasons": retirement["reasons"],
        "automatic_deletion_performed": retirement["automatic_deletion_performed"],
    }
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
