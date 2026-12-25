# -*- coding: utf-8 -*-
"""按 2026-12-25 既有预下载日志重建审计投影；不联网、不重跑、不猜历史时刻。"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.chart_prefetch_audit import load_status, record_attempt  # noqa: E402

DAY = "2026-12-25"
if load_status(ROOT, DAY).get("attempts"):
    raise SystemExit("attempts already exist; refusing duplicate reconstruction")

locked = {
    "skipped": "locked",
    "locked": True,
    "skipped_locked": True,
    "skip_reason_counts": {"skipped_locked": 1},
}
failed = {
    "daily_full": {
        "requested": 5410,
        "got": 8,
        "skipped": 5396,
        "failed": 6,
        "failed_codes": [
            {"code": code, "reason": "provider_no_data"}
            for code in ("920046", "920299", "920375", "920508", "920556", "920682")
        ],
    }
}
record_attempt(ROOT, DAY, 3, locked, retrospective=True, observed_at=None)
status = record_attempt(ROOT, DAY, 4, failed, retrospective=True, observed_at=None)
assert len(status["attempts"]) == 2
assert status["final_backfill_status"] == "failed"
assert len(status["failed_codes"]) == 6
assert not status["watcher_events"]
print("reconstructed attempts=2 final_backfill_status=failed failed_codes=6")
