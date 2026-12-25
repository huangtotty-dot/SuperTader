import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import osc_sentiment_entry_shadow as S

root = S.ROOT
record_fp = root / S.OUT_REL / "records" / "2026-12-25.json"
before = hashlib.sha256(record_fp.read_bytes()).hexdigest()
result = S.settle_record("2026-12-25", "2026-12-25", root=root, repair_mode=True)
after = hashlib.sha256(record_fp.read_bytes()).hexdigest()
assert before == after, "冻结 record 不得被迟到补建修改"
summary = S.build_summary(root)
print(json.dumps({
    "result": result,
    "record_sha256_before": before,
    "record_sha256_after": after,
    "sample": summary.get("sample"),
}, ensure_ascii=False, indent=2, allow_nan=False))
