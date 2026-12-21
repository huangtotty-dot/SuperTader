"""只读汇总 2026-12-21 日复盘所需的少量原始字段。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    ROOT / "t_io/cache/daily_kline/603776.json",
    ROOT / "t_io/cache/daily_kline/002963.json",
    ROOT / "t_io/cache/daily_kline/index_sh000300.json",
    ROOT / "t_io/state/weak_strong_book/fills_2026-12-14.json",
    ROOT / "t_io/state/weak_strong_book/fills_2026-12-18.json",
    ROOT / "t_io/state/weak_strong_book/positions.json",
]
CODES = {"300097", "300220", "301276", "603839", "300310", "603776", "002963"}
DATES = {"2026-12-18", "2026-12-21"}


def load(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def brief(value: Any) -> str:
    if isinstance(value, dict):
        return f"dict(keys={list(value)[:30]})"
    if isinstance(value, list):
        return f"list(len={len(value)})"
    return repr(value)


def matching_records(value: Any, path: str = "$"):
    if isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
        direct_date = any(str(value.get(k, ""))[:10] in DATES for k in ("date", "trade_date", "day", "datetime"))
        direct_code = str(value.get("code", value.get("symbol", "")))[:6] in CODES
        # 只打印自身就是记录的字典，避免重复打印整个父级大对象。
        is_container = any(k in value for k in ("rows", "buys", "open", "closed", "backfill_rounds"))
        if (direct_date and not is_container) or (direct_code and len(text) < 12000):
            print(f"RECORD {path}: {text[:12000]}")
            return
        for key, child in value.items():
            matching_records(child, f"{path}.{key}")
    elif isinstance(value, list):
        for i, child in enumerate(value):
            matching_records(child, f"{path}[{i}]")


for file in FILES:
    print("\n" + "=" * 30)
    print(file.relative_to(ROOT))
    data = load(file)
    print("ROOT", brief(data))
    if isinstance(data, dict):
        for key, value in data.items():
            print(f"FIELD {key}: {brief(value)}")
        if isinstance(data.get("rows"), list):
            print("RECENT_ROWS", json.dumps(data["rows"][-3:], ensure_ascii=False))
        for section in ("open", "closed"):
            if isinstance(data.get(section), dict):
                for code in sorted(CODES):
                    if code in data[section]:
                        print(f"POSITION {section}.{code}", json.dumps(data[section][code], ensure_ascii=False))
    matching_records(data)
