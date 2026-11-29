# -*- coding: utf-8 -*-
"""补充核查本轮尚未覆盖的半导体候选股（只读，不写 watchlist）。"""
from __future__ import annotations

import csv
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "remaining"
TOOL = Path(r"C:/Users/Lenovo/AppData/Roaming/kimi-desktop/daimon-share/daimon/runtime/kimi-code/home/plugins/managed/ifind/scripts/ifind_tool.py")
EXTRA = {
    "002049", "300046", "300053", "300077", "300327", "300623", "300661", "300671",
    "300782", "600198", "603160", "603501", "688048", "688052", "688107", "688213",
    "688216", "688230", "688234", "688249", "688325", "688352", "688380", "688381",
    "688403", "688458", "688478", "688484", "688486", "688498", "688508", "688584",
    "688601", "688728", "688783", "688798", "688981", "688153",
}


def ticker(code: str) -> str:
    if code.startswith(("92", "83", "87", "43")):
        return code + ".BJ"
    return code + (".SH" if code.startswith(("5", "6", "9")) else ".SZ")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    watch = json.loads((ROOT / "stock_hunter/watchlist_concept.json").read_text(encoding="utf-8"))
    audit = {x["code"] for x in json.loads((ROOT / "data_cleaning/semiconductor_audit_20261027.json").read_text(encoding="utf-8"))}
    profiled = set()
    for path in Path(__file__).resolve().parent.rglob("profile_*.csv"):
        if OUT in path.parents:
            continue
        with path.open(encoding="utf-8-sig", newline="") as fh:
            profiled.update(row["thscode"].split(".")[0] for row in csv.DictReader(fh))

    def semi(rec):
        values = [rec.get("category")] + [rec.get(f"category{i}") for i in range(1, 10)]
        return any("半导体" in str(v or "").split("|") for v in values)

    current = {code for code, rec in watch.items()
               if isinstance(rec, dict) and code not in audit and semi(rec)}
    codes = sorted((current | EXTRA) - profiled)
    (OUT / "codes.json").write_text(json.dumps(codes, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"待查询 {len(codes)} 只：{','.join(codes)}")
    log = []
    for n, start in enumerate(range(0, len(codes), 3), 1):
        batch = codes[start:start + 3]
        csv_path = OUT / f"profile_{n:02d}.csv"
        params = {"ticker": ",".join(ticker(c) for c in batch),
                  "file_path": str(csv_path), "request_time": "2026-11-29", "format": "json"}
        params_path = OUT / f"params_{n:02d}.json"
        params_path.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        cmd = [sys.executable, str(TOOL), "call", "--api-name", "ifind_get_stock_info",
               "--params-file", str(params_path)]
        try:
            proc = subprocess.run(cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
                                  capture_output=True, timeout=120)
            item = {"batch": n, "codes": batch, "returncode": proc.returncode,
                    "stdout": proc.stdout, "stderr": proc.stderr,
                    "csv": str(csv_path), "csv_exists": csv_path.exists()}
        except subprocess.TimeoutExpired:
            item = {"batch": n, "codes": batch, "returncode": None, "error": "timeout",
                    "csv": str(csv_path), "csv_exists": csv_path.exists()}
        log.append(item)
        print(f"[{n:02d}] {','.join(batch)} rc={item['returncode']} csv={item['csv_exists']}")
        if item["returncode"] != 0 or not item["csv_exists"]:
            print((item.get("stdout") or "")[:2500], (item.get("stderr") or "")[:1000])
        (OUT / "query_log.json").write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(0.25)
    failed = [x for x in log if x["returncode"] != 0 or not x["csv_exists"]]
    print(f"完成：{len(log) - len(failed)}/{len(log)} 批成功；失败 {len(failed)} 批")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
